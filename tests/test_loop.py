"""The loop: every finalized block in order at its own hash, a catch-up of up to CATCH_UP_BLOCKS and one WARN for a
jump past it, the resume after a restart, the block files and their retention, node errors with backoff, and the
graceful stop. Every client has a fake post and the FakeClock; the loop's waits are Waits below, which moves that
clock and returns the stop flag, as stop.wait does."""

import json
import logging
import signal
import threading

import pytest

from dtaostats import config, main
from dtaostats.rpc import Client
from .fakes import BLOCK, SELFCHECK_NETUID, WRITE_TIME, FakeClock, FakeNode

URL = "http://node.invalid"
NODE_ERROR = ("no usable answer from NODE_URL=http://node.invalid ({}); set NODE_URL to your subtensor node's RPC, "
              "for example http://<host>:9944; next try in {} s")
NAVIGATION = ("chain_getFinalizedHead", "chain_getBlockHash")  # the requests that name no block hash


@pytest.fixture(autouse=True)
def info_lines(caplog):
    """Every test here sees the log at LOG_LEVEL=INFO, the default."""
    caplog.set_level(logging.INFO)


class MovingNode(FakeNode):
    """The golden-2 node as a chain that grows: the finalized head at each poll is the next number of `heads`; every
    block up to it has a hash (the recorded one at BLOCK) and a header naming its number; all other answers are the
    recorded ones. When `heads` runs out it sets `stop` and keeps the last head. `hashes` lists, per POST, the block
    numbers its requests name by hash."""

    def __init__(self, heads, stop):
        super().__init__()
        self.recorded = self.head
        self.header = self.calls[("chain_getHeader",)]
        self.heads, self.stop, self.number = list(heads), stop, None
        self.looks, self.hashes = [], []

    def hash_of(self, number):
        return self.recorded if number == BLOCK else f"0x{number:064x}"

    def number_of(self, block_hash):
        return BLOCK if block_hash == self.recorded else int(block_hash, 16)

    def __call__(self, url, body):
        self.hashes.append({self.number_of(request["params"][-1]) for request in json.loads(body)
                            if request["method"] not in NAVIGATION})
        return super().__call__(url, body)

    def answer(self, method, params):
        if method == "chain_getFinalizedHead":
            if self.heads:
                self.number = self.heads.pop(0)
            else:
                self.stop.set()
            self.looks.append(self.number)
            return {"result": self.hash_of(self.number)}
        if method == "chain_getBlockHash":
            return {"result": self.hash_of(params[0]) if params[0] <= self.number else None}
        if method == "chain_getHeader":
            return {"result": {**self.header, "number": hex(self.number_of(params[0]))}}
        return super().answer(method, params)


class Waits:
    """The loop's wait on the FakeClock: records each wait, calls `hook(n)` on the n-th (0-based), moves the clock
    unless the stop flag is set, and returns the flag."""

    def __init__(self, clock, stop, hook=None):
        self.clock, self.stop, self.hook, self.seen = clock, stop, hook, []

    def __call__(self, seconds):
        self.seen.append(seconds)
        if self.hook:
            self.hook(len(self.seen) - 1)
        if not self.stop.is_set():
            self.clock.sleep(seconds)
        return self.stop.is_set()


def settings(out_dir, retention=7200, catch_up=100):
    return config.Config(node_url=URL, request_spacing=0.0, poll_seconds=1.0, retention_blocks=retention,
                         horizons=(7200, 50400, 201600), out_dir=str(out_dir), log_level="INFO",
                         catch_up_blocks=catch_up)


def run_loop(out_dir, heads, retention=7200, catch_up=100, wrap=None, hook=None):
    """main.loop on a MovingNode until its heads run out; (node, waits, stop). wrap(node, stop) -> a post."""
    stop = threading.Event()
    node, clock = MovingNode(heads, stop), FakeClock()
    post = node if wrap is None else wrap(node, stop)
    client = Client(URL, post=post, clock=clock, sleep=clock.sleep)
    waits = Waits(clock, stop, hook)
    main.loop(client, settings(out_dir, retention, catch_up), SELFCHECK_NETUID, stop, waits, now=lambda: WRITE_TIME)
    return node, waits, stop


def written(caplog):
    """The block of each run's one INFO line, in log order."""
    return [int(r.getMessage().split()[0][6:]) for r in caplog.records if r.getMessage().startswith("block=")]


def loud(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def tree(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def block_files(*numbers):
    return [f"blocks/dtaostats-{number}.json" for number in numbers]


def test_every_finalized_block_in_order_at_its_own_hash(tmp_path, caplog):
    """The head moves B -> B+1 -> B+1 (unchanged) -> B+6: 7 runs, B to B+6 in order, each once, each reading at its
    own block's hash; no WARN; a file per block, the newest the latest JSON; no temp file anywhere."""
    caplog.set_level(logging.INFO)
    node, waits, _ = run_loop(tmp_path, [BLOCK, BLOCK + 1, BLOCK + 1, BLOCK + 6])
    numbers = list(range(BLOCK, BLOCK + 7))
    assert node.looks == [BLOCK, BLOCK + 1, BLOCK + 1, BLOCK + 6, BLOCK + 6]
    assert written(caplog) == numbers and loud(caplog) == []
    # per POST: the poll's header names the head; each run's 2 reads name its own block only
    assert [found for found in node.hashes if found] == [
        {BLOCK}, {BLOCK}, {BLOCK}, {BLOCK + 1}, {BLOCK + 1}, {BLOCK + 1}, {BLOCK + 6},
        *({n} for n in numbers[2:] for _ in range(2))]
    assert waits.seen == [0.0, 0.0, 1.0, 0.0]  # after a pass that ran, at once; after an unmoved head POLL_SECONDS
    assert tree(tmp_path) == ["blocks", *block_files(*numbers), "dtaostats.csv", "dtaostats.json"]
    for number in numbers:
        assert json.loads((tmp_path / f"blocks/dtaostats-{number}.json").read_text())["block"] == number
    assert (tmp_path / f"blocks/dtaostats-{BLOCK + 6}.json").read_bytes() == (tmp_path / "dtaostats.json").read_bytes()
    assert caplog.records[-1].getMessage() == "stopped: the last files stay"


def test_exactly_one_info_line_per_block_at_log_level_info(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    run_loop(tmp_path, [BLOCK, BLOCK + 3])
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert info[:-1] == [line for line in info if line.startswith("block=")]  # then the one "stopped" line
    assert written(caplog) == list(range(BLOCK, BLOCK + 4))
    assert info[0].startswith(f"block={BLOCK} calls=3/16 mb_down=0.6")
    assert " forecast_age=none rows=128 selfcheck=ok undefined=0" in info[0]


def test_a_head_more_than_the_bound_past_jumps_once_with_one_warn(tmp_path, caplog):
    """101 blocks past the newest block written: one jump to the head, one WARN, then in order again."""
    run_loop(tmp_path, [BLOCK, BLOCK + 101, BLOCK + 102])
    assert written(caplog) == [BLOCK, BLOCK + 101, BLOCK + 102]
    assert loud(caplog) == [f"jumped from block {BLOCK} to the finalized head {BLOCK + 101}: 100 blocks skipped "
                            f"({BLOCK + 1}..{BLOCK + 100}), more than the catch-up bound of 100"]
    assert tree(tmp_path) == ["blocks", *block_files(BLOCK, BLOCK + 101, BLOCK + 102), "dtaostats.csv",
                              "dtaostats.json"]


@pytest.mark.parametrize("behind, runs", [(3, [1, 2, 3]), (4, [4])])
def test_the_catch_up_bound_is_a_setting(tmp_path, caplog, behind, runs):
    run_loop(tmp_path, [BLOCK, BLOCK + behind], catch_up=3)
    assert written(caplog) == [BLOCK, *(BLOCK + n for n in runs)]
    assert len(loud(caplog)) == (behind > 3)


def test_a_restart_resumes_after_the_newest_block_file_and_writes_none_twice(tmp_path, caplog):
    blocks = tmp_path / "blocks"
    blocks.mkdir()
    (blocks / f"dtaostats-{BLOCK}.json").write_text("written before the restart")
    (blocks / f"dtaostats-{BLOCK - 5}.json").write_text("older")
    node, _, _ = run_loop(tmp_path, [BLOCK + 3])
    assert written(caplog) == [BLOCK + 1, BLOCK + 2, BLOCK + 3] and loud(caplog) == []
    assert (blocks / f"dtaostats-{BLOCK}.json").read_text() == "written before the restart"
    assert [found for found in node.hashes if found] == [
        {BLOCK + 3}, *({n} for n in range(BLOCK + 1, BLOCK + 4) for _ in range(2))]


def test_a_restart_too_far_behind_jumps_with_one_warn(tmp_path, caplog):
    (tmp_path / "blocks").mkdir()
    (tmp_path / "blocks" / f"dtaostats-{BLOCK - 200}.json").write_text("an old run")
    run_loop(tmp_path, [BLOCK])
    assert written(caplog) == [BLOCK]
    assert loud(caplog) == [f"jumped from block {BLOCK - 200} to the finalized head {BLOCK}: 199 blocks skipped "
                            f"({BLOCK - 199}..{BLOCK - 1}), more than the catch-up bound of 100"]


def test_a_head_not_past_the_newest_block_writes_nothing(tmp_path, caplog):
    run_loop(tmp_path, [BLOCK + 1, BLOCK])
    assert written(caplog) == [BLOCK + 1] and loud(caplog) == []


FOREIGN = ["notes.txt", "dtaostats-1.json.bak", "dtaostats-x.json", "xdtaostats-1.json", "dtaostats-1.jsonx",
           "dtaostats-.json", "dtaostats-1.json.tmp", ".dtaostats-1.json", "dtaostats-1.JSON", "dtaostats--1.json"]


def test_retention_keeps_the_newest_blocks_and_touches_no_other_name(tmp_path):
    blocks = tmp_path / "blocks"
    blocks.mkdir()
    for name in FOREIGN:
        (blocks / name).write_text("not a block file")
    (blocks / "dtaostats-5.json").mkdir()  # a folder with a block file's name: not a regular file, it stays
    (blocks / f"dtaostats-{BLOCK - 1}.json").write_text("an old block file")  # older than the newest 3: deleted
    run_loop(tmp_path, [BLOCK, BLOCK + 5], retention=3)
    kept = block_files(BLOCK + 3, BLOCK + 4, BLOCK + 5)
    assert tree(tmp_path) == sorted(["blocks", "dtaostats.csv", "dtaostats.json", "blocks/dtaostats-5.json",
                                     *(f"blocks/{name}" for name in FOREIGN), *kept])


@pytest.mark.parametrize("old_folder", [True, False])
def test_retention_0_keeps_no_block_file_only_the_latest_pair(tmp_path, old_folder):
    if old_folder:
        (tmp_path / "blocks").mkdir()
        (tmp_path / "blocks" / f"dtaostats-{BLOCK - 1}.json").write_text("an old block file")
    run_loop(tmp_path, [BLOCK, BLOCK + 1], retention=0)
    assert tree(tmp_path) == ["blocks"] * old_folder + ["dtaostats.csv", "dtaostats.json"]
    assert json.loads((tmp_path / "dtaostats.json").read_text())["block"] == BLOCK + 1


DOWN = 8
STEPS = [2, 4, 8, 16, 32, 60, 60, 60]  # capped at 60 s


@pytest.mark.parametrize("failure, reason", [
    (ConnectionRefusedError(111, "Connection refused"), "ConnectionRefusedError: [Errno 111] Connection refused"),
    (TimeoutError("timed out"), "TimeoutError: timed out"),
    ((502, b"bad gateway"), "HTTP 502"),
    ((200, b"<html>"), "answer is not JSON: Expecting value: line 1 column 1 (char 0)"),
], ids=["refused", "timeout", "http-502", "not-json"])
def test_a_dead_node_backs_off_with_one_error_line_a_step_no_traceback_and_no_file(tmp_path, caplog, failure,
                                                                                    reason):
    caplog.set_level(logging.INFO)
    (tmp_path / "dtaostats.json").write_text("the last good file")
    down = [DOWN]

    def wrap(node, stop):
        def post(url, body):
            if down[0]:
                down[0] -= 1
                assert tree(tmp_path) == ["dtaostats.json"]  # nothing written while the node is down
                assert (tmp_path / "dtaostats.json").read_text() == "the last good file"
                if isinstance(failure, Exception):
                    raise failure
                return failure
            return node(url, body)
        return post

    _, waits, _ = run_loop(tmp_path, [BLOCK], wrap=wrap)
    assert waits.seen == [*STEPS, 0.0]
    gave_up = "" if reason.startswith("answer") else "; gave up after 1 attempt"
    errors = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in errors] == [
        ("ERROR", NODE_ERROR.format(reason + gave_up, step), None) for step in STEPS]
    assert f"node answers again after {sum(STEPS)} s" in [r.getMessage() for r in caplog.records]
    assert written(caplog) == [BLOCK]
    assert [main.backoff(n) for n in range(1, 10)] == [2, 4, 8, 16, 32, 60, 60, 60, 60]


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_keep_the_one_hour_pause(tmp_path, caplog, status):
    caplog.set_level(logging.INFO)
    first = [True]

    def wrap(node, stop):
        def post(url, body):
            if first and first.pop():
                return status, b"slow down"
            return node(url, body)
        return post

    _, waits, _ = run_loop(tmp_path, [BLOCK], wrap=wrap)
    assert waits.seen == [3600, 0.0]
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in caplog.records if r.levelno >= logging.WARNING] == [
        ("ERROR", f"HTTP {status} from the node; no reads for 3600 s", None)]


def test_a_bug_logs_one_traceback_a_step_and_backs_off_the_same_way(tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    real, broken = main.reads.snapshot, [3]

    def snapshot(answers):
        if broken[0]:
            broken[0] -= 1
            raise KeyError("a bug")
        return real(answers)

    empty_while_failing = []

    def hook(n):
        if n < 3:
            empty_while_failing.append(list(tmp_path.iterdir()) == [])

    monkeypatch.setattr(main.reads, "snapshot", snapshot)
    _, waits, _ = run_loop(tmp_path, [BLOCK] * 4, hook=hook)  # each try polls the head again
    assert waits.seen == [2, 4, 8, 0.0]
    assert empty_while_failing == [True] * 3
    errors = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [(r.levelname, r.getMessage(), r.exc_info[0]) for r in errors] == [
        ("ERROR", f"run failed; the last good files stay; next try in {step} s", KeyError) for step in (2, 4, 8)]
    assert written(caplog) == [BLOCK]


def test_a_stop_during_a_wait_ends_the_loop_at_once(tmp_path, caplog):
    """SIGTERM's handler, called in-process during the wait after an unmoved head: no further poll."""
    caplog.set_level(logging.INFO)
    handlers = []

    def hook(n):
        if n == 1:
            handlers[0](signal.SIGTERM, None)

    def wrap(node, stop):
        handlers.append(main.stop_handler(stop))
        return node

    node, waits, stop = run_loop(tmp_path, [BLOCK, BLOCK, BLOCK + 1], wrap=wrap, hook=hook)
    assert stop.is_set() and node.looks == [BLOCK, BLOCK]
    assert waits.seen == [0.0, 1.0]
    assert written(caplog) == [BLOCK]
    assert caplog.records[-1].getMessage() == "stopped: the last files stay"


def test_a_stop_during_a_run_finishes_that_write_first_and_runs_no_further_block(tmp_path, caplog):
    """SIGTERM's handler, called during the read of block B+1 in a catch-up to B+3: B+1 is written, then the loop
    ends."""
    def wrap(node, stop):
        handler = main.stop_handler(stop)

        def post(url, body):
            if any(request["method"] == "state_getRuntimeVersion" and request["params"] == [node.hash_of(BLOCK + 1)]
                   for request in json.loads(body)):
                handler(signal.SIGTERM, None)
            return node(url, body)
        return post

    node, waits, stop = run_loop(tmp_path, [BLOCK, BLOCK + 3, BLOCK + 4], wrap=wrap)
    assert stop.is_set() and node.looks == [BLOCK, BLOCK + 3]
    assert written(caplog) == [BLOCK, BLOCK + 1]
    assert tree(tmp_path) == ["blocks", *block_files(BLOCK, BLOCK + 1), "dtaostats.csv", "dtaostats.json"]
    assert waits.seen == [0.0]


def test_a_stop_while_it_polls_the_head_starts_no_run(tmp_path):
    def wrap(node, stop):
        handler = main.stop_handler(stop)

        def post(url, body):
            handler(signal.SIGINT, None)
            return node(url, body)
        return post

    node, waits, _ = run_loop(tmp_path, [BLOCK], wrap=wrap)
    assert (node.looks, len(node.batches), tree(tmp_path), waits.seen) == ([BLOCK], 1, [], [])


def test_main_runs_the_loop_stops_on_sigterm_and_exits_0(tmp_path, monkeypatch, caplog):
    """main.main without --once: the start line, both handlers installed, the loop; SIGTERM (its installed handler,
    called during the run) ends it after the write, exit 0."""
    caplog.set_level(logging.INFO)
    installed = {}
    monkeypatch.setattr(main.signal, "signal", lambda signum, handler: installed.update({signum: handler}))
    node, clock = FakeNode(), FakeClock()

    def post(url, body):
        if len(node.batches) == 3:  # the poll's 2 POSTs and the block's hash are done; this is its read
            installed[signal.SIGTERM](signal.SIGTERM, None)
        if len(node.batches) == 8:  # a loop that ignored SIGTERM (it polls once a second): end the test here
            raise SystemExit("the loop went on after SIGTERM")
        return node(url, body)

    def client(url, spacing):
        return Client(url, spacing=spacing, post=post, clock=clock, sleep=clock.sleep)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    assert main.main(["--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 0
    assert sorted(installed) == sorted([signal.SIGTERM, signal.SIGINT])
    assert tree(tmp_path) == ["blocks", *block_files(BLOCK), "dtaostats.csv", "dtaostats.json"]
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0] == ("dtaostats 0.1.0 loop: NODE_URL=http://node.invalid REQUEST_SPACING=0.0 POLL_SECONDS=1.0 "
                        "RETENTION_BLOCKS=7200 CATCH_UP_BLOCKS=100 HORIZONS=7200,50400,201600 SIM_WORKERS=3 "
                        f"OUT_DIR={tmp_path} LOG_LEVEL=INFO spec=497")
    assert lines[-1] == "stopped: the last files stay"
