"""RpcClient against a local websocket server that drops its first connection."""
import asyncio
import json
import unittest

import websockets

from dtaostats.rpc import RpcClient


class ReconnectTest(unittest.TestCase):
    def test_many_failed_calls_reconnect_once(self):
        async def scenario():
            connections = []

            async def handler(ws):
                connections.append(ws)
                async for msg in ws:
                    if len(connections) == 1:       # first connection: drop it
                        await ws.close()
                        return
                    req = json.loads(msg)
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": req["id"],
                                              "result": req["params"][0]}))

            async with websockets.serve(handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                rpc = RpcClient(f"ws://127.0.0.1:{port}", timeout=5, max_inflight=4)
                rpc_sleep = asyncio.sleep
                async with rpc:
                    # no real back-off wait in the test
                    asyncio.sleep = lambda s: rpc_sleep(0)
                    try:
                        out = await asyncio.gather(*(rpc.call("echo", [i]) for i in range(12)))
                    finally:
                        asyncio.sleep = rpc_sleep
            return out, len(connections)

        with self.assertLogs("dtaostats.rpc", "WARNING"):     # the retries are logged
            out, n_connections = asyncio.run(scenario())
        self.assertEqual(out, list(range(12)))
        self.assertEqual(n_connections, 2)


class SubscriptionTest(unittest.TestCase):
    def test_notifications_reach_the_queue_and_end_with_the_connection(self):
        async def scenario():
            async def handler(ws):
                req = json.loads(await ws.recv())
                # a notification may even arrive before the subscription id
                await ws.send(json.dumps({"jsonrpc": "2.0", "method": "chain_finalizedHead",
                                          "params": {"subscription": "s1",
                                                     "result": {"number": "0x1"}}}))
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": "s1"}))
                await ws.send(json.dumps({"jsonrpc": "2.0", "method": "chain_finalizedHead",
                                          "params": {"subscription": "s1",
                                                     "result": {"number": "0x2"}}}))
                await ws.close()

            async with websockets.serve(handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                async with RpcClient(f"ws://127.0.0.1:{port}", timeout=5) as rpc:
                    q = await rpc.subscribe("chain_subscribeFinalizedHeads")
                    return [await asyncio.wait_for(q.get(), 5) for _ in range(3)]

        got = asyncio.run(scenario())
        self.assertEqual(got, [{"number": "0x1"}, {"number": "0x2"}, None])


class RedactTest(unittest.TestCase):
    def test_redact_url(self):
        from dtaostats.util import redact_url
        self.assertEqual(redact_url("wss://user:secret@node.example:9944/rpc?key=abc"),
                         "wss://node.example:9944")
        self.assertEqual(redact_url("ws://127.0.0.1:9944"), "ws://127.0.0.1:9944")
        self.assertEqual(redact_url("not a url"), "<url>")

    def test_filter_cleans_messages_and_tracebacks(self):
        import logging
        from dtaostats.util import RedactFilter
        url = "wss://node.example:443/key/abc123"
        f = RedactFilter([url])
        try:
            raise ConnectionError(f"cannot reach {url}")
        except ConnectionError:
            import sys
            rec = logging.LogRecord("x", logging.ERROR, "", 0, "failed %s", (url,), sys.exc_info())
        f.filter(rec)
        self.assertNotIn("abc123", rec.getMessage())
        self.assertNotIn("abc123", rec.exc_text)
        self.assertIn("wss://node.example:443", rec.exc_text)


if __name__ == "__main__":
    unittest.main()
