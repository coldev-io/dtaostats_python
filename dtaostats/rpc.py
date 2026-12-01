"""Small JSON-RPC client for a substrate node over a single websocket.

Every request is counted so a run can report exactly how much work it asked
of the node. Requests may be pipelined (several in flight on one connection),
bounded by ``max_inflight`` to stay gentle on shared public endpoints.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging

import websockets

log = logging.getLogger(__name__)


class RpcError(RuntimeError):
    pass


class RpcClient:
    def __init__(self, url: str, timeout: float = 60.0, max_inflight: int = 4, retries: int = 3):
        self.url = url
        self.timeout = timeout
        self.retries = retries
        self._sem = asyncio.Semaphore(max_inflight)
        self._ids = itertools.count(1)
        self._ws = None
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.calls = 0
        self.bytes_in = 0
        self.by_method: dict[str, int] = {}

    async def __aenter__(self):
        await self._connect()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def _connect(self):
        self._ws = await websockets.connect(self.url, max_size=2**28, open_timeout=self.timeout,
                                            ping_interval=20, ping_timeout=self.timeout)
        self._reader = asyncio.create_task(self._read_loop())
        log.debug("connected to %s", self.url)

    async def close(self):
        if self._reader:
            self._reader.cancel()
        if self._ws:
            await self._ws.close()
        self._ws = None

    async def _read_loop(self):
        try:
            async for msg in self._ws:
                self.bytes_in += len(msg)
                data = json.loads(msg)
                fut = self._pending.pop(data.get("id"), None)
                if fut and not fut.done():
                    fut.set_result(data)
        except Exception as e:  # connection dropped: fail everything in flight
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError(f"websocket closed: {e!r}"))
            self._pending.clear()

    async def _reconnect(self):
        async with self._lock:
            await self.close()
            await self._connect()

    async def call(self, method: str, params: list | None = None):
        params = params or []
        for attempt in range(self.retries + 1):
            async with self._sem:
                req_id = next(self._ids)
                fut = asyncio.get_running_loop().create_future()
                self._pending[req_id] = fut
                self.calls += 1
                self.by_method[method] = self.by_method.get(method, 0) + 1
                try:
                    await self._ws.send(json.dumps(
                        {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}))
                    resp = await asyncio.wait_for(fut, self.timeout)
                except (ConnectionError, asyncio.TimeoutError, websockets.ConnectionClosed) as e:
                    self._pending.pop(req_id, None)
                    if attempt == self.retries:
                        raise RpcError(f"{method} failed after {attempt + 1} attempts: {e!r}")
                    wait = 2 ** attempt
                    log.warning("%s: %r, reconnecting in %ss", method, e, wait)
                    await asyncio.sleep(wait)
                    await self._reconnect()
                    continue
            if "error" in resp:
                raise RpcError(f"{method}: {resp['error']}")
            return resp["result"]

    def stats(self) -> str:
        methods = ", ".join(f"{m}={n}" for m, n in sorted(self.by_method.items()))
        return f"{self.calls} RPC calls ({methods}), {self.bytes_in / 1e6:.2f} MB received"

