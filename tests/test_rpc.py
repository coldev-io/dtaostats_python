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


if __name__ == "__main__":
    unittest.main()
