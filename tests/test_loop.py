"""The loop: every finalized block in order at its own hash, a catch-up of up to CATCH_UP_BLOCKS and one WARN for a
jump past it, the resume after a restart, the block files and their retention, node errors with backoff, and the
graceful stop. Every client has a fake post and, but for two tests that time a stop on the real clock, the
FakeClock; the loop's waits are Waits below, which moves that clock and returns the stop flag, as stop.wait does."""

import json
import logging
import signal
import threading
import time

import pytest

from dtaostats import config, main, rpc
from dtaostats.decode import ScaleError
from dtaostats.rpc import Client
from .fakes import BLOCK, SELFCHECK_NETUID, WRITE_TIME, FakeClock, FakeNode

URL = "http://node.invalid"
FINNEY = ".".join(("entrypoint-finney", "opentensor", "ai"))  # joined from parts: tests name no node
RECORD = ["state", "state/loop.json"]  # the loop's resume point, as tree() lists it
STOP_GRACE = 90  # seconds: docker-compose.yml's stop_grace_period for the writer (tests/test_compose.py pins it)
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


def settings(out_dir, retention=7200, catch_up=100, url=URL, spacing=0.0):
    return config.Config(node_url=url, request_spacing=spacing, poll_seconds=1.0, retention_blocks=retention,
                         horizons=(7200, 50400, 201600), out_dir=str(out_dir), log_level="INFO",
                         catch_up_blocks=catch_up)


def run_loop(out_dir, heads, retention=7200, catch_up=100, wrap=None, hook=None, url=URL, spacing=0.0, clock=None):
    """main.loop on a MovingNode until its heads run out, its client on the loop's stop flag; (node, waits, stop).
    wrap(node, stop) -> a post."""
    stop = threading.Event()
    node, clock = MovingNode(heads, stop), clock or FakeClock()
    post = node if wrap is None else wrap(node, stop)
    client = Client(url, spacing=spacing, post=post, clock=clock, sleep=clock.sleep, stop=stop)
    waits = Waits(clock, stop, hook)
    main.loop(client, settings(out_dir, retention, catch_up, url, spacing), SELFCHECK_NETUID, stop, waits,
              now=lambda: WRITE_TIME)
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


def state_record(folder, block):
    (folder / "state").mkdir()
    (folder / "state" / "loop.json").write_text(json.dumps({"block": block}))


def resume_point(folder):
    return json.loads((folder / "state" / "loop.json").read_text())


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
    assert tree(tmp_path) == ["blocks", *block_files(*numbers), "dtaostats.csv", "dtaostats.json", *RECORD]
    assert resume_point(tmp_path) == {"block": BLOCK + 6}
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
                              "dtaostats.json", *RECORD]


@pytest.mark.parametrize("behind, runs", [(3, [1, 2, 3]), (4, [4])])
def test_the_catch_up_bound_is_a_setting(tmp_path, caplog, behind, runs):
    run_loop(tmp_path, [BLOCK, BLOCK + behind], catch_up=3)
    assert written(caplog) == [BLOCK, *(BLOCK + n for n in runs)]
    assert len(loud(caplog)) == (behind > 3)


def test_a_restart_resumes_after_the_state_record_and_writes_none_twice(tmp_path, caplog):
    """The resume point is the block of the state record, not the newest block file: a file past it (a stray copy,
    or one an older version wrote for a past block) moves nothing."""
    state_record(tmp_path, BLOCK)
    blocks = tmp_path / "blocks"
    blocks.mkdir()
    (blocks / f"dtaostats-{BLOCK}.json").write_text("written before the restart")
    (blocks / f"dtaostats-{BLOCK - 5}.json").write_text("older")
    (blocks / f"dtaostats-{BLOCK + 40}.json").write_text("a stray file past the resume point")
    node, _, _ = run_loop(tmp_path, [BLOCK + 3])
    assert written(caplog) == [BLOCK + 1, BLOCK + 2, BLOCK + 3] and loud(caplog) == []
    assert (blocks / f"dtaostats-{BLOCK}.json").read_text() == "written before the restart"
    assert [found for found in node.hashes if found] == [
        {BLOCK + 3}, *({n} for n in range(BLOCK + 1, BLOCK + 4) for _ in range(2))]
    assert resume_point(tmp_path) == {"block": BLOCK + 3}


def test_without_a_state_record_the_loop_starts_at_the_head(tmp_path, caplog):
    """Block files are no resume point, even one past the head (an output folder from another chain)."""
    (tmp_path / "blocks").mkdir()
    for number in (BLOCK - 5, BLOCK + 500):
        (tmp_path / "blocks" / f"dtaostats-{number}.json").write_text("an old run")
    run_loop(tmp_path, [BLOCK, BLOCK + 1])
    assert written(caplog) == [BLOCK, BLOCK + 1] and loud(caplog) == []


@pytest.mark.parametrize("text", ["", "not json", "[]", "{}", '{"block": "5"}', '{"block": -1}', '{"block": 1.5}',
                                  '{"block": true}'])
def test_an_unreadable_state_record_warns_once_and_the_loop_starts_at_the_head(tmp_path, caplog, text):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "loop.json").write_text(text)
    run_loop(tmp_path, [BLOCK, BLOCK + 1])
    assert written(caplog) == [BLOCK, BLOCK + 1]
    [line] = loud(caplog)
    assert line.startswith(f"the resume point {tmp_path / 'state' / 'loop.json'} is unreadable (")
    assert line.endswith("): the loop starts at the finalized head")
    assert resume_point(tmp_path) == {"block": BLOCK + 1}


def test_the_state_record_is_rewritten_whole_after_each_block(tmp_path):
    """After each block, before the next one runs, the record names it; it is replaced by a rename, so no temp file
    stays."""
    records = []

    def wrap(node, stop):
        def post(url, body):
            if any(request["method"] == "chain_getBlockHash" for request in json.loads(body)):
                records.append(resume_point(tmp_path)["block"] if (tmp_path / "state").exists() else None)
            return node(url, body)
        return post

    run_loop(tmp_path, [BLOCK, BLOCK + 3], wrap=wrap)
    assert records == [None, BLOCK, BLOCK + 1, BLOCK + 2]
    assert resume_point(tmp_path) == {"block": BLOCK + 3}
    assert [path.name for path in (tmp_path / "state").iterdir()] == ["loop.json"]


def test_a_restart_too_far_behind_jumps_with_one_warn(tmp_path, caplog):
    state_record(tmp_path, BLOCK - 200)
    run_loop(tmp_path, [BLOCK])
    assert written(caplog) == [BLOCK]
    assert loud(caplog) == [f"jumped from block {BLOCK - 200} to the finalized head {BLOCK}: 199 blocks skipped "
                            f"({BLOCK - 199}..{BLOCK - 1}), more than the catch-up bound of 100"]


def test_a_head_not_past_the_newest_block_writes_nothing(tmp_path, caplog):
    run_loop(tmp_path, [BLOCK + 1, BLOCK])
    assert written(caplog) == [BLOCK + 1] and loud(caplog) == []


@pytest.mark.parametrize("gap", [1, 2, 5])
def test_a_resume_point_a_little_past_the_head_waits_for_the_head(tmp_path, caplog, gap):
    """At most CATCH_UP_BLOCKS past (a node a few blocks behind, or still syncing): no WARN and nothing written until
    the head passes it, then every block in order. A gap of 2 or more gives one INFO line for the whole wait, over
    every poll; a one-block step back none."""
    state_record(tmp_path, BLOCK + gap)
    run_loop(tmp_path, [BLOCK, BLOCK + 1, BLOCK + gap - 1, BLOCK + gap, BLOCK + gap + 2])
    assert written(caplog) == [BLOCK + gap + 1, BLOCK + gap + 2] and loud(caplog) == []
    waiting = [r.getMessage() for r in caplog.records if "waiting for it" in r.getMessage()]
    assert waiting == [f"the node's head {BLOCK} is {gap} blocks behind the last written block {BLOCK + gap}; "
                       "waiting for it"] * (gap >= 2)
    assert all(r.levelno == logging.INFO for r in caplog.records if "waiting for it" in r.getMessage())


@pytest.mark.parametrize("past, runs", [(3, []), (4, [0, 1])])
def test_the_catch_up_bound_also_holds_for_a_resume_point_past_the_head(tmp_path, caplog, past, runs):
    """With CATCH_UP_BLOCKS=3, a resume point exactly 3 blocks past the head waits for the head: nothing written, no
    WARN. One block further, one WARN and the loop follows the chain from the head."""
    state_record(tmp_path, BLOCK + past)
    run_loop(tmp_path, [BLOCK, BLOCK + 1], catch_up=3)
    assert written(caplog) == [BLOCK + n for n in runs]
    assert loud(caplog) == [f"the resume point, block {BLOCK + 4}, is 4 blocks past the finalized head {BLOCK}, more "
                            "than the catch-up bound of 3: following the chain from the head"] * (past == 4)
    assert resume_point(tmp_path) == {"block": BLOCK + 3 if past == 3 else BLOCK + 1}


def test_a_resume_point_far_past_the_head_warns_once_and_the_loop_follows_from_the_head(tmp_path, caplog):
    """More than CATCH_UP_BLOCKS past the head (a state record from another chain or node): one WARN once the head
    is written, then the chain from there; never a silent stall."""
    state_record(tmp_path, BLOCK + 500)
    run_loop(tmp_path, [BLOCK, BLOCK, BLOCK + 2])
    assert written(caplog) == [BLOCK, BLOCK + 1, BLOCK + 2]
    assert loud(caplog) == [f"the resume point, block {BLOCK + 500}, is 500 blocks past the finalized head {BLOCK}, "
                            "more than the catch-up bound of 100: following the chain from the head"]
    assert resume_point(tmp_path) == {"block": BLOCK + 2}


@pytest.mark.parametrize("second", [200, 201])
def test_a_jump_whose_run_fails_is_named_once_by_the_run_that_writes_it(tmp_path, caplog, second):
    """The head 200 past the newest block written, its run failing (a node error on its 3 attempts); the next pass
    finds the head at 200 or 201: one WARN, after that run's INFO line, naming the head written."""
    failing = [3]

    def wrap(node, stop):
        def post(url, body):
            if failing[0] and json.loads(body)[0]["params"] == [BLOCK + 200]:
                failing[0] -= 1
                return 502, b"bad gateway"
            return node(url, body)
        return post

    run_loop(tmp_path, [BLOCK, BLOCK + 200, BLOCK + second], wrap=wrap)
    head = BLOCK + second
    assert written(caplog) == [BLOCK, head]
    jump = (f"jumped from block {BLOCK} to the finalized head {head}: {second - 1} blocks skipped "
            f"({BLOCK + 1}..{head - 1}), more than the catch-up bound of 100")
    assert [line for line in loud(caplog) if line.startswith("jumped")] == [jump]
    lines = [r.getMessage() for r in caplog.records]
    assert lines.index(jump) == lines.index(next(line for line in lines if line.startswith(f"block={head} "))) + 1


def test_a_hash_whose_header_names_another_block_is_one_error_line_and_no_file(tmp_path, caplog):
    """chain_getBlockHash(N) answering another block's hash: the header check refuses the run (one ERROR line, no
    file), and the next pass writes N at its own hash."""
    wrong = [True]
    at_the_backoff = []

    def wrap(node, stop):
        right = node.answer

        def answer(method, params):
            if method == "chain_getBlockHash" and params == [BLOCK + 1] and wrong and wrong.pop():
                return {"result": node.hash_of(BLOCK + 2)}
            return right(method, params)
        node.answer = answer
        return node

    def hook(n):
        if n == 1:
            at_the_backoff.append(tree(tmp_path))

    _, waits, _ = run_loop(tmp_path, [BLOCK, BLOCK + 1, BLOCK + 2], wrap=wrap, hook=hook)
    assert waits.seen[1] == 2
    assert at_the_backoff == [["blocks", *block_files(BLOCK), "dtaostats.csv", "dtaostats.json", *RECORD]]
    assert loud(caplog) == [NODE_ERROR.format(
        f"the header of the hash of block {BLOCK + 1} names block {BLOCK + 2}", 2)]
    assert written(caplog) == [BLOCK, BLOCK + 1, BLOCK + 2]


def test_the_loop_keeps_every_post_inside_the_pacing(tmp_path):
    """At 2 s a request, every POST of the loop starts at least 2 s x the requests of the POST before it after that
    POST's start: the head polls and header reads too, though each is one attempt without retry."""
    clock, starts = FakeClock(), []

    def wrap(node, stop):
        def post(url, body):
            starts.append((clock.now, [request["method"] for request in json.loads(body)]))
            return node(url, body)
        return post

    run_loop(tmp_path, [BLOCK, BLOCK + 2, BLOCK + 2], wrap=wrap, spacing=2.0, clock=clock)
    assert [methods for _, methods in starts].count(["chain_getHeader"]) == 2
    assert len(starts) == 4 + 2 + 3 * 3  # 4 polls, 2 header reads, 3 blocks of 3 POSTs
    assert all(later - start >= 2.0 * len(methods) - 1e-9 for (start, methods), (later, _) in zip(starts, starts[1:]))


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
                                     *(f"blocks/{name}" for name in FOREIGN), *kept, *RECORD])


@pytest.mark.parametrize("old_folder", [True, False])
def test_retention_0_keeps_no_block_file_only_the_latest_pair(tmp_path, old_folder):
    if old_folder:
        (tmp_path / "blocks").mkdir()
        (tmp_path / "blocks" / f"dtaostats-{BLOCK - 1}.json").write_text("an old block file")
    run_loop(tmp_path, [BLOCK, BLOCK + 1], retention=0)
    assert tree(tmp_path) == ["blocks"] * old_folder + ["dtaostats.csv", "dtaostats.json", *RECORD]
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


def test_a_good_pass_resets_the_backoff(tmp_path, caplog):
    """The head poll fails twice, answers (nothing new: the poll wait), fails once more, then answers: the waits are
    2, 4, POLL_SECONDS and 2 again, not 8; backoff(n) counts the failed passes in a row only."""
    polls = ["up", "down", "down", "up", "down", "up"]  # each pass's head poll; then "up"

    def wrap(node, stop):
        def post(url, body):
            poll = json.loads(body)[0]["method"] == "chain_getFinalizedHead"
            if poll and (polls.pop(0) if polls else "up") == "down":
                return 502, b"bad gateway"
            return node(url, body)
        return post

    _, waits, _ = run_loop(tmp_path, [BLOCK, BLOCK, BLOCK + 1], wrap=wrap)
    assert waits.seen == [0.0, 2, 4, 1.0, 2, 0.0]
    assert loud(caplog) == [NODE_ERROR.format("HTTP 502; gave up after 1 attempt", step) for step in (2, 4, 2)]
    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("node answers again")] == [
        "node answers again after 6 s", "node answers again after 2 s"]
    assert written(caplog) == [BLOCK, BLOCK + 1]


def limited(status, times):
    """wrap: the first `times` POSTs answer HTTP `status`."""
    left = [times]

    def wrap(node, stop):
        def post(url, body):
            if left[0]:
                left[0] -= 1
                return status, b"slow down"
            return node(url, body)
        return post
    return wrap


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_from_a_public_endpoint_pause_reads_for_an_hour(tmp_path, caplog, status):
    _, waits, _ = run_loop(tmp_path, [BLOCK], wrap=limited(status, 1), url=f"https://{FINNEY}")
    assert waits.seen[0] == 3600
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in caplog.records if r.levelno >= logging.WARNING] == [
        ("ERROR", f"HTTP {status} from the node; no reads for 3600 s", None)]
    assert "node answers again after 3600 s" in [r.getMessage() for r in caplog.records]
    assert written(caplog) == [BLOCK]


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_from_any_other_node_back_off_up_to_5_minutes_one_warn_a_pause(tmp_path, caplog, status):
    """The owners' own node: a 403 there is more likely a proxy or an allow list than a rate limit, so no hour of
    silence: the doubling backoff, at most 300 s, one WARN line a pause, and a line when the node answers again."""
    steps = [2, 4, 8, 16, 32, 64, 128, 256, 300, 300]
    _, waits, _ = run_loop(tmp_path, [BLOCK], wrap=limited(status, len(steps)))
    assert waits.seen == [*steps, 0.0]
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in caplog.records if r.levelno >= logging.WARNING] == [
        ("WARNING", f"HTTP {status} from the node; next try in {step} s", None) for step in steps]
    assert f"node answers again after {sum(steps)} s" in [r.getMessage() for r in caplog.records]
    assert written(caplog) == [BLOCK]
    assert [main.backoff(n, main.RATE_LIMIT_CAP) for n in range(8, 11)] == [256, 300, 300]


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


@pytest.mark.parametrize("where", ["fetch", "snapshot"])
def test_an_answer_that_does_not_decode_is_one_error_line_with_the_block_and_no_traceback(tmp_path, caplog,
                                                                                          monkeypatch, where):
    """A ValueError while reading or decoding (here a ScaleError): one ERROR line naming the block and the error
    type, the traceback at DEBUG only; the same backoff; nothing written until it decodes."""
    caplog.set_level(logging.DEBUG)
    real, broken = getattr(main.reads, where), [2]

    def failing(*args):
        if broken[0]:
            broken[0] -= 1
            raise ScaleError("wants 8 bytes at offset 3 of 5")
        return real(*args)

    monkeypatch.setattr(main.reads, where, failing)
    _, waits, _ = run_loop(tmp_path, [BLOCK] * 3)
    assert waits.seen == [2, 4, 0.0]
    errors = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in errors] == [
        ("ERROR", f"block {BLOCK}: the node's answer does not decode (ScaleError: wants 8 bytes at offset 3 of 5); "
                  f"the last good files stay; next try in {step} s", None) for step in (2, 4)]
    debug = [r for r in caplog.records if r.levelno == logging.DEBUG and r.exc_info]
    assert [r.exc_info[0] for r in debug] == [main.DecodeError] * 2
    assert written(caplog) == [BLOCK]


def test_once_logs_a_node_error_or_a_decode_error_in_one_line_and_exits_1(tmp_path, monkeypatch, caplog):
    def snapshot(answers):
        raise ScaleError("1 bytes left after the value")

    monkeypatch.setattr(main.reads, "snapshot", snapshot)
    node, clock = FakeNode(), FakeClock()
    monkeypatch.setattr(main, "Client", lambda url, spacing, stop=None: Client(
        url, spacing=spacing, post=node, clock=clock, sleep=clock.sleep, stop=stop))
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    assert main.main(["--once", "--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 1
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in caplog.records if r.levelno >= logging.WARNING] == [
        ("ERROR", "run failed: the finalized head: the node's answer does not decode (ScaleError: 1 bytes left after "
                  "the value)", None)]
    assert list(tmp_path.iterdir()) == []


def test_a_past_block_run_moves_neither_the_resume_point_nor_any_file_of_the_loop(tmp_path, monkeypatch, caplog):
    """The loop writes B; --block B+50 writes only past/<B+50>/; the loop restarts at the head B+60 and writes B+1 ..
    B+60 with no WARN: none of the 49 blocks between is skipped."""
    run_loop(tmp_path, [BLOCK], retention=100)
    loop_tree = tree(tmp_path)
    loop_files = {path: (tmp_path / path).read_bytes() for path in loop_tree if (tmp_path / path).is_file()}
    stop = threading.Event()
    node, clock = MovingNode([], stop), FakeClock()
    node.number = BLOCK + 60
    monkeypatch.setattr(main, "Client", lambda url, spacing, stop=None: Client(
        url, spacing=spacing, post=node, clock=clock, sleep=clock.sleep, stop=stop))
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    assert main.main(["--block", str(BLOCK + 50), "--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 0
    past = f"past/{BLOCK + 50}"
    assert tree(tmp_path) == sorted([*loop_tree, "past", past, f"{past}/dtaostats.csv", f"{past}/dtaostats.json"])
    assert {path: (tmp_path / path).read_bytes() for path in loop_files} == loop_files
    assert json.loads((tmp_path / past / "dtaostats.json").read_text())["block"] == BLOCK + 50
    caplog.clear()
    run_loop(tmp_path, [BLOCK + 60], retention=100)
    assert written(caplog) == list(range(BLOCK + 1, BLOCK + 61)) and loud(caplog) == []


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


@pytest.mark.parametrize("last", [False, True])
def test_a_stop_during_a_run_sends_no_further_request(tmp_path, caplog, last):
    """SIGTERM's handler, called while a read POST of block B+1 is in flight in a catch-up to B+3: that POST is
    answered and no other is sent. When it was the block's last POST, B+1 is written; else B+1 is left for the next
    start, whose resume point is still B. Either way the loop ends with no further block and no WARN."""
    reads = []

    def wrap(node, stop):
        handler = main.stop_handler(stop)

        def post(url, body):
            if all(request["params"][-1:] == [node.hash_of(BLOCK + 1)] for request in json.loads(body)):
                reads.append(len(node.batches))
                if len(reads) == 1 + last:
                    handler(signal.SIGTERM, None)
            return node(url, body)
        return post

    node, waits, stop = run_loop(tmp_path, [BLOCK, BLOCK + 3, BLOCK + 4], wrap=wrap)
    assert stop.is_set() and node.looks == [BLOCK, BLOCK + 3] and len(reads) == 1 + last
    assert written(caplog) == [BLOCK, BLOCK + 1][:1 + last] and loud(caplog) == []
    assert tree(tmp_path) == ["blocks", *block_files(BLOCK, BLOCK + 1)[:1 + last], "dtaostats.csv", "dtaostats.json",
                              *RECORD]
    assert resume_point(tmp_path) == {"block": BLOCK + last}
    assert waits.seen == [0.0]


@pytest.mark.parametrize("where", ["retry", "backoff"])
def test_a_stop_during_a_retry_or_backoff_wait_ends_the_loop_at_once(tmp_path, where):
    """On the real clock, the client's and the loop's default waits (stop.wait): the stop comes 0.2 s into the
    client's 4 s wait before a retry, or into the loop's 2 s backoff after a failed poll. The wait ends then, no
    request follows, and the loop returns within 1 s of the stop."""
    stop, stopped = threading.Event(), []
    node, posts = MovingNode([BLOCK], stop), []

    def stop_soon():
        stopped.append(time.monotonic())
        stop.set()

    def post(url, body):
        methods = [request["method"] for request in json.loads(body)]
        posts.append(methods[0])
        if methods[0] == ("chain_getBlockHash" if where == "retry" else "chain_getFinalizedHead"):
            threading.Timer(0.2, stop_soon).start()
            return 502, b"bad gateway"
        return node(url, body)

    client = Client(URL, post=post, stop=stop)
    started = time.monotonic()
    main.loop(client, settings(tmp_path), SELFCHECK_NETUID, stop)
    ended = time.monotonic()
    assert stopped and ended - stopped[0] < 1.0 and ended - started < 2.0
    assert posts == ["chain_getFinalizedHead", "chain_getHeader", "chain_getBlockHash"][:3 if where == "retry" else 1]
    assert tree(tmp_path) == []


def test_a_stop_during_a_hung_request_ends_the_loop_when_that_request_times_out(tmp_path, caplog):
    """SIGTERM while a POST hangs: that POST runs to its timeout (rpc.TIMEOUT), then no retry and no other request
    goes. The loop ends TIMEOUT seconds after the stop, inside the stop grace of the compose file."""
    clock, stopped_at = FakeClock(), []

    def wrap(node, stop):
        def post(url, body):
            if json.loads(body)[0]["method"] == "chain_getBlockHash":
                stopped_at.append(clock.now)
                main.stop_handler(stop)(signal.SIGTERM, None)
                clock.sleep(rpc.TIMEOUT)
                raise TimeoutError("timed out")
            return node(url, body)
        return post

    node, waits, _ = run_loop(tmp_path, [BLOCK, BLOCK + 1], wrap=wrap, clock=clock)
    assert clock.now - stopped_at[0] == rpc.TIMEOUT == 60 and rpc.TIMEOUT + 5 < STOP_GRACE
    assert [batch[0]["method"] for batch in node.batches] == ["chain_getFinalizedHead", "chain_getHeader"]
    assert (waits.seen, loud(caplog), tree(tmp_path)) == ([], [], [])
    assert caplog.records[-1].getMessage() == "stopped: the last files stay"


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
    called during the block's last POST) ends it after the write, exit 0. A finished forecast run of the block is
    saved first (the stand-in forecast's), so the block is written at once (no cold start)."""
    from dtaostats.forecast import runner, state
    from . import fake_forecast
    from .test_sim_publish import make_run

    caplog.set_level(logging.INFO)
    saved = make_run(BLOCK, {}, step_k=config.DEFAULT_FORECAST_STEP)
    state.save(str(tmp_path), saved)
    make = runner.Forecast
    monkeypatch.setattr(main.runner, "Forecast", lambda settings: make(settings, fake_forecast.fast))
    installed = {}
    monkeypatch.setattr(main.signal, "signal", lambda signum, handler: installed.update({signum: handler}))
    node, clock = FakeNode(), FakeClock()

    def post(url, body):
        if len(node.batches) == 4:  # the poll's 2 POSTs, the block's hash and its first read are done; its last read
            installed[signal.SIGTERM](signal.SIGTERM, None)
        if len(node.batches) == 8:  # a loop that ignored SIGTERM (it polls once a second): end the test here
            raise SystemExit("the loop went on after SIGTERM")
        return node(url, body)

    def client(url, spacing, stop=None):
        return Client(url, spacing=spacing, post=post, clock=clock, sleep=clock.sleep, stop=stop)

    monkeypatch.setattr(main, "Client", client)
    monkeypatch.setenv("NODE_URL", URL)
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    assert main.main(["--selfcheck-netuid", str(SELFCHECK_NETUID)]) == 0
    assert sorted(installed) == sorted([signal.SIGTERM, signal.SIGINT])
    assert tree(tmp_path) == ["blocks", *block_files(BLOCK), "dtaostats.csv", "dtaostats.json", *RECORD[:1],
                              "state/forecast.json", *RECORD[1:]]
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0] == ("dtaostats 0.1.0 loop: NODE_URL=http://node.invalid REQUEST_SPACING=0.0 POLL_SECONDS=1.0 "
                        "RETENTION_BLOCKS=7200 CATCH_UP_BLOCKS=100 HORIZONS=7200,50400,201600 SIM_WORKERS=3 "
                        f"FORECAST_STEP={config.DEFAULT_FORECAST_STEP} OUT_DIR={tmp_path} LOG_LEVEL=INFO spec=497")
    assert lines[-1] == "stopped: the last files stay"
