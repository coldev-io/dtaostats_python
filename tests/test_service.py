"""The follow loop, driven step by step against a stand-in for the node."""

import dataclasses
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dtaostats import config, output, service
from dtaostats.rpc import NodeBusy, NodeUnavailable, RpcError

from .helpers import BLOCK, snapshot


class Node:
    """Answers like `NodeClient`, from snapshots held in memory."""

    def __init__(self, *snapshots):
        self.snapshots = {snap.block_hash: snap for snap in snapshots}
        self.head = snapshots[-1].block_hash
        self.down = False
        self.busy_for = 0.0
        self.rationed = set()  # hashes of blocks whose state is refused for load
        self.calls = 0
        self.fetched = []

    def head_hash(self, finalized=False):
        self.calls += 1
        if self.down:
            raise NodeUnavailable("connection refused")
        if self.busy_for:
            raise NodeBusy(self.busy_for, "HTTP 429")
        return self.head

    def fetch(self, client, block_hash, like=None):
        self.calls += 1
        if block_hash in self.rationed:
            raise NodeBusy(10.0, "Historical work rate limit exceeded")
        if block_hash not in self.snapshots:
            raise RpcError("State already discarded")
        self.fetched.append(block_hash)
        return self.snapshots[block_hash]

    def close(self):
        pass


def just_made(snap, age=0.0):
    """`snap` as a block the chain made `age` seconds ago: the recorded blocks are from the past."""
    return dataclasses.replace(snap, values={**snap.values, "Now": (time.time() - age) * 1000.0})


def later(snap, blocks, age=0.0):
    """A stand-in for a later block: the same state under another number and hash."""
    values = {**snap.values, "Number": snap.block + blocks, "ParentHash": "0xunknown"}
    block_hash = "0x" + f"{blocks % 2**64:x}".rjust(64, "0")
    return just_made(dataclasses.replace(snap, block=snap.block + blocks, block_hash=block_hash, values=values), age)


class Loop(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.settings = config.load(
            {"OUT_DIR": self.folder.name, "HORIZONS": "1h=300", "SCENARIOS": "hold", "WORKERS": "1", "LOG_EVERY": "2"},
            environ={},
        )
        self.node = Node(just_made(snapshot(BLOCK)), just_made(snapshot(BLOCK + 1)))
        patcher = mock.patch.object(service, "fetch", self.node.fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.service = service.Service(self.settings, client=self.node)
        self.addCleanup(lambda: [job.process.kill() for job in self.service.jobs])

    def step(self):
        """One turn of the loop, waiting for a worker instead of for the clock."""
        self.service._poll()
        self.service._start_waiting()
        self.service._collect(60.0)

    def document(self, name="dtaostats.json"):
        return json.loads((Path(self.folder.name) / name).read_text())

    def test_a_new_block_is_read_checked_and_written(self):
        with self.assertLogs("dtaostats", "INFO") as logs:
            self.step()
        document = self.document()
        self.assertEqual(document["block"], BLOCK + 1)
        self.assertEqual(document["meta"]["check"]["block"], BLOCK + 1)
        self.assertTrue(document["meta"]["check"]["ok"])
        self.assertEqual(self.document(f"blocks/{BLOCK + 1}.json"), document)
        self.assertTrue((Path(self.folder.name) / "dtaostats.csv").exists())
        self.assertEqual(self.service.written, 1)
        self.assertIn(f"block {BLOCK + 1} written", logs.output[0])
        # The head, the block and its parent: the parent only because nothing was read before.
        self.assertEqual(self.node.fetched, [snapshot(BLOCK + 1).block_hash, snapshot(BLOCK).block_hash])

    def test_an_unchanged_head_costs_one_request(self):
        self.step()
        calls = self.node.calls
        self.service._poll()
        self.assertEqual(self.node.calls, calls + 1)
        self.assertIsNone(self.service.waiting)
        self.assertGreater(self.service.next_poll, time.monotonic())

    def test_the_block_read_last_serves_as_the_next_parent(self):
        self.node.head = snapshot(BLOCK).block_hash
        self.step()  # block 9640282; its own parent is unknown to the stand-in
        self.assertIsNone(self.document()["meta"]["check"])
        self.node.head = snapshot(BLOCK + 1).block_hash
        fetched = len(self.node.fetched)
        self.step()
        self.assertEqual(len(self.node.fetched), fetched + 1)  # the parent was not read again
        self.assertTrue(self.document()["meta"]["check"]["ok"])

    def test_the_newest_block_wins_while_the_worker_is_busy(self):
        first = snapshot(BLOCK + 1)
        second, third = later(first, 1), later(first, 2)
        self.node.snapshots.update({second.block_hash: second, third.block_hash: third})
        self.service._poll()
        self.service._start_waiting()  # the worker is now busy with the first block
        for snap in (second, third):
            self.node.head = snap.block_hash
            self.service._poll()
            self.service._start_waiting()
        self.assertEqual(self.service.waiting[0].block, third.block)
        self.assertEqual(self.service.skipped, 1)
        with self.assertLogs("dtaostats", "INFO") as logs:
            self.service._collect(60.0)  # the first block is done
            self.service._start_waiting()
            self.service._collect(60.0)  # and so is the newest
        self.assertEqual(self.document()["block"], third.block)
        self.assertFalse((Path(self.folder.name) / "blocks" / f"{second.block}.json").exists())
        self.assertTrue(any("1 skipped" in line for line in logs.output), logs.output)

    def test_an_outage_is_said_once_and_retried_with_growing_pauses(self):
        self.node.down = True
        with self.assertLogs("dtaostats", "WARNING") as logs:
            self.service._poll()
            first_pause = self.service.next_poll - time.monotonic()
            self.service._poll()
            second_pause = self.service.next_poll - time.monotonic()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("node not answering", logs.output[0])
        self.assertGreater(second_pause, first_pause)
        self.node.down = False
        with self.assertLogs("dtaostats", "INFO") as logs:
            self.step()
        self.assertIn("node answering again", logs.output[0])
        self.assertEqual(self.document()["block"], BLOCK + 1)
        self.assertEqual(self.service.backoff, 1.0)

    def test_a_busy_node_is_left_alone_for_as_long_as_it_asks(self):
        self.node.busy_for = 45.0
        with self.assertLogs("dtaostats", "WARNING") as logs:
            self.service._poll()
        self.assertIn("node busy (HTTP 429); retrying until it answers", logs.output[0])
        self.assertGreater(self.service.next_poll - time.monotonic(), 44.0)

    def test_a_parent_the_node_rations_costs_the_check_and_nothing_else(self):
        self.node.rationed.add(snapshot(BLOCK).block_hash)
        self.step()
        self.assertEqual(self.document()["block"], BLOCK + 1)
        self.assertIsNone(self.document()["meta"]["check"])
        self.assertIsNone(self.service.down_since)

    def test_blocks_that_were_never_the_head_count_as_skipped(self):
        self.step()
        ahead = later(snapshot(BLOCK + 1), 4)
        self.node.snapshots[ahead.block_hash] = ahead
        self.node.head = ahead.block_hash
        self.service._poll()
        self.assertEqual(self.service.skipped, 3)

    def test_a_node_that_is_behind_is_said_once_and_read_at_the_chains_pace(self):
        self.step()
        old = [later(snapshot(BLOCK + 1), blocks, age=3 * 86400) for blocks in (500, 1000)]
        current = later(snapshot(BLOCK + 1), 1500)
        with self.assertLogs("dtaostats", "INFO") as logs:
            for snap in old + [current]:
                self.node.snapshots[snap.block_hash] = snap
                self.node.head = snap.block_hash
                self.service._poll()
                pause = self.service.next_poll - time.monotonic()
                # A node that imports old blocks has a new head at every look: one in eleven seconds is read.
                self.assertAlmostEqual(pause, 11.0 if snap in old else 10.5, delta=1.0)
        self.assertEqual(len(logs.output), 2, logs.output)
        self.assertIn(f"block {old[0].block} is 4320 minutes old: the node is behind the chain", logs.output[0])
        self.assertIn(f"block {current.block}: the node's head is current again", logs.output[1])
        self.assertEqual(self.service.skipped, 2)  # the two that waited for the worker, not the thousand passed

    def test_an_emptied_folder_is_filled_again(self):
        self.step()
        for path in Path(self.folder.name).iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        ahead = later(snapshot(BLOCK + 1), 1)
        self.node.snapshots[ahead.block_hash] = ahead
        self.node.head = ahead.block_hash
        self.step()
        self.assertEqual(self.document()["block"], ahead.block)
        self.assertEqual(self.document(f"blocks/{ahead.block}.json")["block"], ahead.block)
        self.assertEqual(self.service.failed, 0)

    def test_the_latest_file_follows_the_node_when_its_block_numbers_go_back(self):
        # The best chain changed for a shorter one, or the node now serves another chain.
        self.step()
        back = later(snapshot(BLOCK + 1), -1000)
        self.node.snapshots[back.block_hash] = back
        self.node.head = back.block_hash
        self.step()
        self.assertEqual(self.document()["block"], back.block)

    def test_a_write_that_fails_is_said_once_and_again_when_it_ends(self):
        def finish(block):
            job = service.Job(block, time.monotonic(), None, None)
            self.service._finish(job, service.Result(block, "{}", None, 0.1, None))

        full = OSError(28, "No space left on device")
        with self.assertLogs("dtaostats", "INFO") as logs:
            with mock.patch.object(output.os, "replace", side_effect=full):
                finish(1)
                finish(2)
            finish(3)
        self.assertEqual([line.split(":")[0] for line in logs.output].count("ERROR"), 1)
        self.assertIn("block 1: no document: cannot write to", logs.output[0])
        self.assertIn("No space left on device", logs.output[0])
        self.assertIn("block 2: 0 written, 0 skipped, 2 failed", logs.output[1])  # the summary counts them
        self.assertIn("block 3: documents are written again", logs.output[2])
        self.assertEqual(self.service.written, 1)
        self.assertEqual(sorted(path.name for path in (Path(self.folder.name) / "blocks").iterdir()), ["3.json"])

    def test_a_block_that_cannot_be_computed_is_reported_and_the_loop_goes_on(self):
        broken = later(snapshot(BLOCK + 1), 1)
        broken = dataclasses.replace(broken, subnets={})  # nothing a projection could start from
        self.node.snapshots[broken.block_hash] = broken
        self.node.head = broken.block_hash
        with self.assertLogs("dtaostats", "ERROR") as logs:
            self.step()
        self.assertIn(f"block {broken.block}: no document", logs.output[0])
        self.assertEqual(self.service.failed, 1)
        self.assertEqual(self.service.jobs, [])
        self.node.head = snapshot(BLOCK + 1).block_hash
        self.step()
        self.assertEqual(self.document()["block"], BLOCK + 1)

    def test_another_runtime_version_is_said_once(self):
        newer = later(snapshot(BLOCK + 1), 1)
        newer.values["LastRuntimeUpgrade"] = 499
        with self.assertLogs("dtaostats", "WARNING") as logs:
            self.service._note_runtime(newer)
            self.service._note_runtime(newer)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("runtime spec 499", logs.output[0])

    def test_a_failing_check_is_said_when_it_starts_and_when_it_ends(self):
        def result(ok):
            check = {"ok": ok, "failed": [] if ok else ["SubnetTaoInEmission"], "max_diff": 0.0 if ok else 1e6}
            return service.Result(block=1, json_text="{}", csv_text=None, seconds=0.1, check=check)

        with self.assertLogs("dtaostats", "INFO") as logs:
            for ok in (True, False, False, True):
                self.service._note_check(result(ok))
        self.assertEqual(len(logs.output), 2)
        self.assertIn("disagrees with the chain on SubnetTaoInEmission", logs.output[0])
        self.assertIn("agrees with the chain again", logs.output[1])
        self.assertEqual((self.service.checked, self.service.check_failed), (4, 2))


class Timing(unittest.TestCase):
    def test_the_next_block_is_expected_twelve_seconds_after_this_one(self):
        snap = later(snapshot(), 0)
        seen = time.monotonic()
        snap.values["Now"] = (time.time() - 2.0) * 1000.0  # produced two seconds ago
        self.assertAlmostEqual(service._next_block_due(snap, seen) - seen, 10.0, delta=0.2)

    def test_a_wrong_clock_cannot_stretch_or_shrink_the_wait_much(self):
        snap = later(snapshot(), 0)
        seen = time.monotonic()
        snap.values["Now"] = (time.time() + 3600.0) * 1000.0  # this machine's clock is an hour behind
        self.assertAlmostEqual(service._next_block_due(snap, seen) - seen, 11.0, delta=0.01)
        snap.values["Now"] = (time.time() - 3600.0) * 1000.0  # or an hour ahead, or the block is old
        self.assertAlmostEqual(service._next_block_due(snap, seen) - seen, 0.5, delta=0.01)


if __name__ == "__main__":
    unittest.main()
