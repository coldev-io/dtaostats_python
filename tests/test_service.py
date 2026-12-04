"""The loop and the command line against a recorded stand-in node (HTTP and WebSocket)."""
import json
import os
import tempfile
import unittest

from dtaostats import chain, service
from dtaostats.rpc import Rpc, RpcError, mask_url

from .fakenode import FakeNode
from .helpers import snapshot


class Node(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = FakeNode([9651270, 9651271])

    @classmethod
    def tearDownClass(cls):
        cls.node.close()

    def test_http_and_websocket_read_the_same_snapshot(self):
        for url in (self.node.http_url, self.node.ws_url):
            rpc = Rpc(url)
            n, h = chain.finalized_block(rpc)
            self.assertEqual(n, 9651271)
            snap = chain.fetch_snapshot(rpc, h)
            ref = snapshot(9651271)
            self.assertEqual(snap["subnets"], ref["subnets"])
            self.assertEqual(snap["globals"], ref["globals"])
            rpc.close()

    def test_node_errors_are_rpc_errors(self):
        rpc = Rpc(self.node.http_url, retries=0)
        with self.assertRaises(RpcError):
            rpc.call("no_such_method")
        with self.assertRaises(RpcError):
            Rpc("http://127.0.0.1:9", retries=0, timeout=2).call("chain_getFinalizedHead")

    def test_url_masking(self):
        self.assertEqual(mask_url("wss://user:key@node.example:443/path?k=1"), "wss://node.example:443")

    def test_header_hash_is_the_block_hash(self):
        for b in (9651270, 9651271):
            h = self.node.by_number[b]
            self.assertEqual(chain.header_hash(self.node.blocks[h]["header"]), h)

    def test_pushed_heads_one_request_per_block(self):
        with tempfile.TemporaryDirectory() as d:
            ns = service.parser().parse_args(["--node", self.node.ws_url, "--out", d, "--no-forecast",
                                              "--keep", "5"])
            loop = service.Loop(service.Settings(ns))
            written = []
            orig = loop.process

            def process(h):
                n = orig(h)
                written.append((n, dict(loop.rpc.usage())))
                if n == 9651271:
                    loop.stop = True
                return n
            loop.process = process
            loop._run_push()
            self.assertEqual([n for n, _ in written], [9651270, 9651271])
            # the second block cost exactly one request: the storage query at its own hash
            self.assertEqual(written[1][1]["requests"] - written[0][1]["requests"], 1)
            doc = json.load(open(os.path.join(d, "dtaostats.json")))
            self.assertEqual(doc["block"], 9651271)
            self.assertEqual(sorted(os.listdir(os.path.join(d, "blocks"))), ["9651270.json", "9651271.json"])
            self.assertEqual(doc["meta"]["spec_version"], 498)
            self.assertEqual(doc["totals"]["block_emission"], 0.5)

    def test_missed_blocks_are_walked_back_from_the_pushed_head(self):
        ns = service.parser().parse_args(["--node", self.node.ws_url, "--no-forecast"])
        loop = service.Loop(service.Settings(ns))
        loop.last_written = 9651269
        head = self.node.blocks[self.node.by_number[9651271]]["header"]
        self.assertEqual(loop._missed(head), [self.node.by_number[9651270], self.node.by_number[9651271]])
        loop.last_written = 9651271 - 100
        self.assertEqual(loop._missed(head), [self.node.by_number[9651271]])  # too far: jump

    def test_polled_heads_over_http(self):
        with tempfile.TemporaryDirectory() as d:
            ns = service.parser().parse_args(["--node", self.node.http_url, "--out", d, "--no-forecast"])
            loop = service.Loop(service.Settings(ns))
            orig = loop.process

            def process(h):
                n = orig(h)
                loop.stop = True
                return n
            loop.process = process
            loop._run_poll()
            self.assertEqual(json.load(open(os.path.join(d, "dtaostats.json")))["block"], 9651271)

    def test_once_with_a_short_forecast(self):
        with tempfile.TemporaryDirectory() as d:
            rc = service.main(["--node", self.node.http_url, "--out", d, "--once", "--horizons", "1",
                               "--step", "60", "--log-level", "WARNING"])
            self.assertEqual(rc, 0)
            doc = json.load(open(os.path.join(d, "dtaostats.json")))
            self.assertEqual(doc["meta"]["forecast"]["from_block"], 9651271)
            self.assertIsNotNone(doc["sn86"]["price_drop_pct"]["1"])
            self.assertIsNotNone(doc["sn86"]["yield_4wpct"])  # 28 days always run for the 4-week columns
            head = open(os.path.join(d, "dtaostats.csv")).readline().strip().split(",")
            self.assertEqual(head[23:26], ["price_drop_one_day%", "price_drop_one_week%", "price_drop_four_weeks%"])

    def test_check_command_replays_the_recorded_block(self):
        rc = service.main(["--node", self.node.http_url, "--check", "9651271"])
        self.assertEqual(rc, 0)


class Settings(unittest.TestCase):
    def parse(self, *args):
        return service.Settings(service.parser().parse_args(list(args)))

    def test_defaults(self):
        s = self.parse()
        self.assertEqual(s.horizons, [1, 7, 28])
        self.assertEqual(s.node, os.environ.get("NODE_URL", "ws://127.0.0.1:9944"))
        self.assertEqual(s.horizon_blocks(), {1: 7200, 7: 50400, 28: 201600})

    def test_bad_values_stop_with_a_message(self):
        for args in (["--horizons", "0"], ["--horizons", "7,7"], ["--horizons", "x"], ["--root-sell", "2"],
                     ["--step", "0"], ["--alpha-out", "other"], ["--catch-up", "-1"]):
            with self.assertRaises(SystemExit, msg=args):
                self.parse(*args)


if __name__ == "__main__":
    unittest.main()
