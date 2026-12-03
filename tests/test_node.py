"""The node client and the reader, against a small HTTP server and a stand-in node."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from dtaostats import rpc, storage
from dtaostats.rpc import NodeBusy, NodeClient, NodeUnavailable, RpcError
from dtaostats.snapshot import fetch


class ScriptedNode(HTTPServer):
    """Answers each request with the next of `replies`: (status, headers, body)."""

    def __init__(self, replies):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.replies = list(replies)
        self.requests = []
        self.addressed = []  # (path, Authorization header) of each request
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        self.server.addressed.append((self.path, self.headers.get("Authorization")))
        status, headers, body = self.server.replies.pop(0)
        if isinstance(body, dict):
            body = json.dumps({"jsonrpc": "2.0", "id": request["id"], **body})
        payload = body.encode()
        self.send_response(status)
        for name, value in {"Content-Length": str(len(payload)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def ok(result):
    return 200, {}, {"result": result}


WORK_LIMIT = {
    "error": {
        "code": -32004,
        "message": "RPC work limit exceeded",
        "data": {"budget": "storage_scan_paged", "reason": "wait_timeout", "retry_after_ms": 416},
    }
}
HISTORY_LIMIT = {
    "error": {
        "code": -32004,
        "message": "Historical work rate limit exceeded",
        "data": {"budget": "historical_references", "policy": "historical_work", "reason": "budget_exhausted"},
    }
}
RATE_LIMIT = {"error": {"code": -32999, "message": "RPC rate limit exceeded"}}  # a node's own limiter
SERVER_BUSY = {"error": {"code": -32009, "message": "Server is busy, try again later"}}  # and its server
GAVE_UP = {"error": {"code": -32603, "message": "Internal error", "data": "Request timeout"}}


class Client(unittest.TestCase):
    def node(self, *replies):
        node = ScriptedNode(replies)
        self.addCleanup(node.server_close)
        self.addCleanup(node.shutdown)
        return node

    def client(self, node, **options):
        client = NodeClient(node.url, **options)
        self.addCleanup(client.close)
        return client

    def test_a_call_returns_the_result_over_one_connection(self):
        node = self.node(ok("0xabc"), ok(["0x01"]))
        client = self.client(node)
        self.assertEqual(client.head_hash(finalized=True), "0xabc")
        self.assertEqual(client.call("state_getKeysPaged", ["0x", 10, None, "0xabc"]), ["0x01"])
        self.assertEqual([request["method"] for request in node.requests], ["chain_getFinalizedHead", "state_getKeysPaged"])
        self.assertEqual(client.calls, 2)

    def test_ws_addresses_are_spoken_to_over_http(self):
        node = self.node(ok("0xabc"))
        client = NodeClient(node.url.replace("http://", "ws://"))
        self.addCleanup(client.close)
        self.assertEqual(client.head_hash(), "0xabc")
        for address in ("ftp://127.0.0.1", "127.0.0.1:9944", "ws://"):
            with self.assertRaisesRegex(ValueError, "not a ws://, wss://, http:// or https:// address"):
                NodeClient(address)

    def test_a_key_in_the_address_reaches_the_node_and_not_the_log(self):
        node = self.node(ok("0xabc"), ok("0xabc"), ok("0xabc"))
        port = node.server_port
        addresses = (
            f"http://127.0.0.1:{port}",
            f"ws://127.0.0.1:{port}/rpc?apikey=k%2F1",
            f"http://me:pass%20word@127.0.0.1:{port}/",
        )
        for address in addresses:
            client = NodeClient(address, timeout=5.0)
            client.head_hash()
            client.close()  # the stand-in serves one connection at a time
        self.assertEqual(node.addressed, [("/", None), ("/rpc?apikey=k%2F1", None), ("/", "Basic bWU6cGFzcyB3b3Jk")])
        self.assertEqual(rpc.loggable(f"ws://127.0.0.1:{port}/rpc?apikey=k%2F1"), f"ws://127.0.0.1:{port}/rpc")
        self.assertEqual(rpc.loggable("https://me:pass@[::1]:9944/"), "https://[::1]:9944/")
        self.assertEqual(rpc.loggable("ws://127.0.0.1:9944"), "ws://127.0.0.1:9944")

    def test_an_error_from_the_node_is_not_retried(self):
        node = self.node((200, {}, {"error": {"code": -32000, "message": "State already discarded"}}))
        with self.assertRaisesRegex(RpcError, "State already discarded"):
            self.client(node).call("state_queryStorageAt", [[], "0x00"])
        self.assertEqual(len(node.requests), 1)

    def test_an_unknown_block_is_an_error(self):
        with self.assertRaisesRegex(RpcError, "block 5 is unknown"):
            self.client(self.node(ok(None))).block_hash(5)

    def test_a_rate_limit_is_waited_out(self):
        limited = (429, {}, '{"error":"Too many requests from this source.","retry_after_seconds":60}')
        node = self.node(limited, (429, {"Retry-After": "7"}, ""), ok("0xabc"))
        with mock.patch.object(rpc.time, "sleep") as sleep, self.assertLogs(rpc.log, "INFO") as logs:
            self.assertEqual(self.client(node).head_hash(), "0xabc")
        self.assertEqual([call.args[0] for call in sleep.call_args_list[:2]], [60.0, 7.0])
        self.assertEqual(len(logs.output), 1)  # the second wait follows at once and is not announced again
        self.assertIn("node busy (HTTP 429); waiting 60 s", logs.output[0])

    def test_a_work_limit_is_waited_out(self):
        node = self.node((200, {}, WORK_LIMIT), ok(["0x01"]))
        with mock.patch.object(rpc.time, "sleep") as sleep, self.assertLogs(rpc.log, "INFO"):
            self.assertEqual(self.client(node).keys("0x", "0xabc"), ["0x01"])
        sleep.assert_called_once_with(rpc.MIN_WAIT)  # 416 ms, raised to the shortest wait

    def test_a_limit_that_names_no_time_is_waited_out_too(self):
        refusals = (HISTORY_LIMIT, RATE_LIMIT, GAVE_UP, SERVER_BUSY)
        node = self.node(*[(200, {}, refusal) for refusal in refusals], ok("0xabc"))
        with mock.patch.object(rpc.time, "sleep") as sleep, self.assertLogs(rpc.log, "INFO") as logs:
            self.assertEqual(self.client(node).head_hash(), "0xabc")
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [rpc.DEFAULT_WAIT] * len(refusals))
        self.assertIn("node busy (Historical work rate limit exceeded); waiting 10 s", logs.output[0])

    def test_a_node_that_stays_busy_is_given_up_on_after_a_while(self):
        node = self.node(*[(200, {}, WORK_LIMIT)] * 3)
        patience = mock.patch.object(rpc, "BUSY_PATIENCE", 2 * rpc.MIN_WAIT)
        with patience, mock.patch.object(rpc.time, "sleep"), self.assertLogs(rpc.log, "INFO"):
            with self.assertRaises(NodeBusy) as raised:
                self.client(node).head_hash()
        self.assertIsInstance(raised.exception, NodeUnavailable)
        self.assertEqual(len(node.requests), 3)

    def test_waiting_does_not_use_up_the_retries(self):
        node = self.node(*[(200, {}, WORK_LIMIT)] * 8, ok("0xabc"))
        with mock.patch.object(rpc.time, "sleep"), self.assertLogs(rpc.log, "INFO"):
            self.assertEqual(self.client(node, retries=1).head_hash(), "0xabc")

    def test_a_node_that_stays_busy_is_mentioned_once_a_minute(self):
        node = self.node(*[(200, {}, WORK_LIMIT), ok("0xabc")] * 4)
        client = self.client(node)
        clock = iter([0.0, 20.0, 70.0, 75.0])  # when each of the four waits begins
        with mock.patch.object(rpc.time, "sleep"), mock.patch.object(rpc.time, "monotonic", lambda: next(clock)):
            with self.assertLogs(rpc.log, "INFO") as logs:
                for _ in range(4):
                    client.head_hash()
        self.assertEqual(len(logs.output), 2)
        self.assertIn("node still busy: waited 2 times, 1 s in all", logs.output[1])

    def test_a_caller_with_other_work_gets_the_waiting_time_instead(self):
        node = self.node((429, {}, '{"retry_after_seconds":60}'))
        with mock.patch.object(rpc.time, "sleep") as sleep:
            with self.assertRaises(NodeBusy) as raised:
                self.client(node, wait_when_busy=False).head_hash()
        self.assertEqual(raised.exception.seconds, 60.0)
        sleep.assert_not_called()

    def test_waiting_times_are_kept_within_bounds(self):
        self.assertEqual(rpc._wait(None, {"retry_after_seconds": 86400}), rpc.MAX_WAIT)
        self.assertEqual(rpc._wait(None, {"retry_after_ms": 1}), rpc.MIN_WAIT)
        self.assertEqual(rpc._wait("Wed, 21 Oct 2026 07:28:00 GMT", None), rpc.DEFAULT_WAIT)
        self.assertEqual(rpc._wait(None, "not json"), rpc.DEFAULT_WAIT)

    def test_a_node_that_is_not_there_is_reported_after_the_retries(self):
        node = self.node()
        client = self.client(node, retries=2, timeout=2.0)
        node.shutdown()
        node.server_close()
        with mock.patch.object(rpc.time, "sleep"):
            with self.assertRaisesRegex(NodeUnavailable, "Error"):
                client.head_hash()
        self.assertEqual(client.calls, 3)

    def test_a_reply_that_is_not_json_counts_as_a_failed_attempt(self):
        node = self.node((200, {}, "<html>bad gateway</html>"), (200, {}, "null"), (200, {}, "[]"), ok("0xabc"))
        with mock.patch.object(rpc.time, "sleep"):
            self.assertEqual(self.client(node).head_hash(), "0xabc")
        self.assertEqual(len(node.requests), 4)

    def test_a_node_that_only_answers_nonsense_is_reported_as_unavailable(self):
        node = self.node(*[(200, {}, "null")] * 2)
        with self.assertRaisesRegex(NodeUnavailable, "not a JSON-RPC reply: b'null'"):
            self.client(node, retries=1).head_hash()


ITEMS = {item.name: item for item in storage.GLOBALS + storage.PER_SUBNET}


class Chain:
    """A stand-in node holding just enough state to say which subnets exist."""

    def __init__(self, netuids):
        self.netuids = set(netuids)
        self.gamma = {}  # netuid -> target of its one gamma share
        self.unconverted = {}  # (netuid, target) -> amount
        self.listings = 0
        self.reads = []

    def keys(self, prefix, at):
        self.listings += 1
        return [storage.map_key(storage.NETWORKS_ADDED, netuid) for netuid in sorted(self.netuids | {0})]

    def storage(self, keys, at):
        self.reads.append(len(keys))
        state = {storage.value_key(ITEMS["TotalNetworks"]): _hex(len(self.netuids) + 1, 2)}
        for netuid in self.netuids:
            state[storage.map_key(storage.NETWORKS_ADDED, netuid)] = "0x01"
            state[storage.map_key(ITEMS["SubnetTAO"], netuid)] = _hex(1000 + netuid, 8)
        for netuid, target in self.gamma.items():
            share = "0x04" + _hex(target, 2)[2:] + _hex(10**18, 8)[2:]  # a vector of one (netuid, u64)
            state[storage.map_key(ITEMS["SubnetGammaEmission"], netuid)] = share
        for pair, amount in self.unconverted.items():
            state[storage.double_map_key(storage.UNCONVERTED_GAMMA, *pair)] = _hex(amount, 8)
        return {key: state[key] for key in keys if key in state}


def _hex(value, width):
    return "0x" + value.to_bytes(width, "little").hex()


class Reader(unittest.TestCase):
    def setUp(self):
        self.chain = Chain([1, 2, 5, 64])
        self.first = fetch(self.chain, "0xaa")

    def test_the_first_read_lists_the_subnets(self):
        self.assertEqual(self.first.netuids, [1, 2, 5, 64])
        self.assertEqual(self.first.column("SubnetTAO"), [1001, 1002, 1005, 1064])
        self.assertEqual(self.first.values["TotalNetworks"], 5)
        self.assertEqual((self.chain.listings, len(self.chain.reads)), (1, 1))

    def test_what_the_node_does_not_return_takes_the_chain_default(self):
        self.assertEqual(self.first.column("Tempo"), [360] * 4)
        self.assertEqual(self.first.column("SubnetEmissionWeights")[0], storage.DEFAULT_EMISSION_WEIGHTS)
        self.assertEqual(self.first.root_tao, 0)

    def test_a_neighbouring_block_is_read_in_one_request(self):
        again = fetch(self.chain, "0xbb", self.first)
        self.assertEqual(again.netuids, self.first.netuids)
        self.assertEqual(again.block_hash, "0xbb")
        self.assertEqual((self.chain.listings, len(self.chain.reads)), (1, 2))

    def test_a_new_subnet_is_noticed(self):
        self.chain.netuids.add(70)
        self.assertEqual(fetch(self.chain, "0xbb", self.first).netuids, [1, 2, 5, 64, 70])
        self.assertEqual(self.chain.listings, 2)

    def test_a_removed_subnet_is_noticed(self):
        self.chain.netuids.remove(5)
        self.assertEqual(fetch(self.chain, "0xbb", self.first).netuids, [1, 2, 64])
        self.assertEqual(self.chain.listings, 2)

    def test_a_subnet_replaced_by_another_is_noticed(self):
        self.chain.netuids.remove(5)
        self.chain.netuids.add(70)  # the count is as before
        self.assertEqual(fetch(self.chain, "0xbb", self.first).netuids, [1, 2, 64, 70])
        self.assertEqual(self.chain.listings, 2)

    def test_gamma_amounts_come_with_the_same_request_once_the_shares_are_known(self):
        self.chain.gamma[2] = 64
        self.chain.unconverted[(2, 64)] = 777
        found = fetch(self.chain, "0xbb", self.first)  # the share is new: a second, small request
        self.assertEqual(found.unconverted_gamma, {(2, 64): 777})
        self.assertEqual(self.chain.reads[-1], 1)
        reads = len(self.chain.reads)
        self.chain.unconverted[(2, 64)] = 778
        self.assertEqual(fetch(self.chain, "0xcc", found).unconverted_gamma, {(2, 64): 778})
        self.assertEqual(len(self.chain.reads), reads + 1)

    def test_a_share_that_is_gone_leaves_no_amount_behind(self):
        self.chain.gamma[2] = 64
        found = fetch(self.chain, "0xbb", self.first)
        del self.chain.gamma[2]
        self.assertEqual(fetch(self.chain, "0xcc", found).unconverted_gamma, {})


if __name__ == "__main__":
    unittest.main()
