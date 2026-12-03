"""The command line, with the recorded blocks in place of a node."""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dtaostats import __main__ as command
from dtaostats import verify
from dtaostats.rpc import NodeUnavailable, RpcError

from .helpers import BLOCK, snapshot


class RecordedNode:
    """Knows blocks 9640282 and 9640283 and has no state before them."""

    def __init__(self, url):
        self.url = url

    def block_hash(self, number):
        return snapshot(number).block_hash

    def head_hash(self, finalized=False):
        return snapshot(BLOCK + 1).block_hash


def recorded(client, block_hash, like=None):
    for block in (BLOCK, BLOCK + 1):
        if snapshot(block).block_hash == block_hash:
            return snapshot(block)
    raise RpcError("state_queryStorageAt: State already discarded")


class CommandLine(unittest.TestCase):
    def run_it(self, *arguments, fetch=recorded):
        printed = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(command.logging, "basicConfig"))
            stack.enter_context(mock.patch.object(command, "NodeClient", RecordedNode))
            stack.enter_context(mock.patch.object(command, "fetch", fetch))
            stack.enter_context(mock.patch.object(verify, "fetch", fetch))
            stack.enter_context(contextlib.redirect_stdout(printed))
            status = command.main(list(arguments))
        return status, printed.getvalue()

    def test_verify_prints_the_table_and_its_status_is_the_verdict(self):
        status, text = self.run_it("verify", "--at", str(BLOCK + 1))
        self.assertEqual(status, 0)
        lines = text.splitlines()
        self.assertEqual(lines[0], "model against chain, runtime spec 498")
        self.assertEqual(lines[1], f"block {BLOCK + 1} simulated from the block before, 132 subnets")
        self.assertTrue(lines[-1].strip().startswith("OK"))

    def test_verify_without_a_block_takes_the_finalized_head(self):
        status, text = self.run_it("verify")
        self.assertEqual(status, 0)
        self.assertIn(f"block {BLOCK + 1} simulated", text)

    def test_a_model_that_differs_gives_status_1(self):
        wrong = copy.deepcopy(snapshot(BLOCK))
        wrong.values["EmissionGateBar"] = wrong.values["EmissionGateBar"] * 101 // 100

        def fetch(client, block_hash, like=None):
            return wrong if block_hash == wrong.block_hash else recorded(client, block_hash, like)

        status, text = self.run_it("verify", "--at", str(BLOCK + 1), fetch=fetch)
        self.assertEqual(status, 1)
        self.assertIn("DIFFERENT", text)

    def test_a_window_the_node_cannot_fill_is_reported_as_far_as_it_goes(self):
        status, text = self.run_it("verify", "--blocks", "400", "--at", str(BLOCK + 1))
        self.assertEqual(status, 2)
        lines = text.splitlines()
        self.assertEqual(lines[1], f"block {BLOCK + 1} simulated from the block before, 132 subnets")
        self.assertTrue(lines[-2].strip().startswith("OK"))
        expected = f"  INCOMPLETE: 1 of 400 blocks; no state from the node before block {BLOCK} ("
        self.assertTrue(lines[-1].startswith(expected), lines[-1])
        self.assertIn("State already discarded", lines[-1])

    def test_an_interrupted_window_is_reported_as_far_as_it_got(self):
        def fetch(client, block_hash, like=None):
            if block_hash == snapshot(BLOCK).values["ParentHash"]:
                raise KeyboardInterrupt
            return recorded(client, block_hash, like)

        status, text = self.run_it("verify", "--blocks", "400", "--at", str(BLOCK + 1), fetch=fetch)
        self.assertEqual(status, 2)
        self.assertEqual(text.splitlines()[-1], "  INCOMPLETE: 1 of 400 blocks; interrupted")

    def test_an_interruption_before_anything_is_done_just_ends_the_command(self):
        def fetch(client, block_hash, like=None):
            raise KeyboardInterrupt

        self.assertEqual(self.run_it("verify", fetch=fetch), (130, ""))
        self.assertEqual(self.run_it("once", "--stdout", fetch=fetch), (130, ""))

    def test_verify_with_no_block_to_compare_fails(self):
        with self.assertLogs(level="ERROR") as logs:
            status, text = self.run_it("verify", "--at", str(BLOCK))
        self.assertEqual((status, text), (2, ""))
        self.assertIn("State already discarded", logs.output[0])
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.run_it("verify", "--blocks", "0")[0], 2)

    def test_once_prints_the_document(self):
        status, text = self.run_it("once", "--at", str(BLOCK + 1), "--stdout", "--horizons", "none")
        self.assertEqual(status, 0)
        document = json.loads(text)
        self.assertEqual(document["block"], BLOCK + 1)
        self.assertTrue(document["meta"]["check"]["ok"])
        self.assertEqual(len([key for key in document if key.startswith("sn")]), 132)

    def test_once_goes_without_the_check_when_the_block_before_is_gone(self):
        status, text = self.run_it("once", "--at", str(BLOCK), "--stdout", "--horizons", "none")
        self.assertEqual(status, 0)
        self.assertIsNone(json.loads(text)["meta"]["check"])

    def test_a_node_that_cannot_be_reached_gives_status_2(self):
        def fetch(client, block_hash, like=None):
            raise NodeUnavailable("ConnectionRefusedError: [Errno 111] Connection refused")

        with self.assertLogs(level="ERROR") as logs:
            status, text = self.run_it("once", "--node", "ws://127.0.0.1:1", fetch=fetch)
        self.assertEqual((status, text), (2, ""))
        self.assertIn("node ws://127.0.0.1:1: ConnectionRefusedError", logs.output[0])

    def test_a_setting_that_makes_no_sense_stops_the_command(self):
        for arguments, said_wrong in (
            (["once", "--horizons", "tomorrow"], "HORIZONS='tomorrow'"),
            (["run", "--node", "127.0.0.1:9944"], "NODE_URL='127.0.0.1:9944': not a ws://"),
        ):
            with self.assertRaises(SystemExit) as stopped, contextlib.redirect_stderr(io.StringIO()) as said:
                command.main(arguments)
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn(said_wrong, said.getvalue())

    def test_once_writes_the_files(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertLogs(level="INFO") as logs:
                status, text = self.run_it("once", "--at", str(BLOCK + 1), "--out", folder, "--horizons", "none")
            self.assertEqual((status, text), (0, ""))
            self.assertIn(f"block {BLOCK + 1} written to {folder}", logs.output[0])
            self.assertEqual(json.loads((Path(folder) / "dtaostats.json").read_text())["block"], BLOCK + 1)
            self.assertTrue((Path(folder) / "dtaostats.csv").exists())
            self.assertTrue((Path(folder) / "blocks" / f"{BLOCK + 1}.json").exists())

    def test_a_folder_that_cannot_be_written_gives_status_2_before_the_node_is_asked(self):
        def fetch(client, block_hash, like=None):
            self.fail("the node was asked")

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "taken").write_text("a file where the folder should be")
            for arguments in (("once",), ("run",)):
                with self.assertLogs(level="ERROR") as logs:
                    status, _ = self.run_it(*arguments, "--out", f"{folder}/taken/out", fetch=fetch)
                self.assertEqual(status, 2)
                self.assertIn(f"cannot write to {folder}/taken/out", logs.output[0])

    def test_a_key_in_the_node_address_stays_out_of_the_log(self):
        def fetch(client, block_hash, like=None):
            raise NodeUnavailable("HTTPException: HTTP 403")

        address = "https://user:secret@node.example/rpc?apikey=secret"
        with self.assertLogs(level="ERROR") as logs:
            status, _ = self.run_it("once", "--stdout", "--node", address, fetch=fetch)
        self.assertEqual(status, 2)
        self.assertIn("node https://node.example/rpc: HTTPException", logs.output[0])
        self.assertNotIn("secret", logs.output[0])


if __name__ == "__main__":
    unittest.main()
