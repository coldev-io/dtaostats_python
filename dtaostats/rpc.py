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

from .util import redact_url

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
        self._generation = 0       # bumped on every (re)connect
        self._subs: dict[str, asyncio.Queue] = {}    # subscription id -> notifications
        self._early: dict[str, list] = {}            # notifications before the id was known
        self.calls = 0
        self.bytes_in = 0
        self.by_method: dict[str, int] = {}

    async def __aenter__(self):
        await self._connect()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def _connect(self):
        try:
            self._ws = await websockets.connect(self.url, max_size=2**28,
                                                open_timeout=self.timeout, ping_interval=20,
                                                ping_timeout=self.timeout)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            # the library's messages may quote the full URL; keep scheme://host:port only
            msg = str(e).replace(self.url, redact_url(self.url))
            raise ConnectionError(f"cannot connect to {redact_url(self.url)}: "
                                  f"{type(e).__name__}: {msg}") from None
        self._reader = asyncio.create_task(self._read_loop())
        self._generation += 1
        log.debug("connected to %s", redact_url(self.url))

    async def close(self):
        if self._reader:
            self._reader.cancel()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("websocket closed"))
        self._pending.clear()
        if self._ws:
            await self._ws.close()
        self._ws = None

    async def _read_loop(self):
        reason = "closed by the server"
        try:
            async for msg in self._ws:
                self.bytes_in += len(msg)
                data = json.loads(msg)
                if "id" not in data and "params" in data:      # subscription notification
                    sub, result = data["params"].get("subscription"), data["params"].get("result")
                    if sub in self._subs:
                        self._subs[sub].put_nowait(result)
                    else:
                        self._early.setdefault(sub, []).append(result)
                    continue
                fut = self._pending.pop(data.get("id"), None)
                if fut and not fut.done():
                    fut.set_result(data)
        except Exception as e:
            reason = repr(e)
        # connection gone (cleanly or not): fail everything in flight now, not at the timeout
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError(f"websocket {reason}"))
        self._pending.clear()
        for q in self._subs.values():      # subscriptions end with the connection
            q.put_nowait(None)
        self._subs.clear()

    async def subscribe(self, method: str, params: list | None = None) -> asyncio.Queue:
        """Start a subscription (e.g. chain_subscribeFinalizedHeads). Notifications arrive
        on the returned queue; None means the connection, and with it the subscription,
        has ended."""
        sub = await self.call(method, params)
        q: asyncio.Queue = asyncio.Queue()
        for result in self._early.pop(sub, []):
            q.put_nowait(result)
        self._subs[sub] = q
        return q

    async def _reconnect(self, seen: int):
        """Reconnect once per failure: callers that failed on the same connection
        (``seen``) wait for the first one's new connection instead of opening their own."""
        async with self._lock:
            if self._generation == seen:
                await self.close()
                await self._connect()

    async def call(self, method: str, params: list | None = None):
        params = params or []
        for attempt in range(self.retries + 1):
            async with self._sem:     # held only while the request is in flight
                req_id = next(self._ids)
                gen = self._generation
                fut = asyncio.get_running_loop().create_future()
                self._pending[req_id] = fut
                self.calls += 1
                self.by_method[method] = self.by_method.get(method, 0) + 1
                try:
                    if self._ws is None:
                        raise ConnectionError("not connected")
                    await self._ws.send(json.dumps(
                        {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}))
                    resp = await asyncio.wait_for(fut, self.timeout)
                except (ConnectionError, asyncio.TimeoutError, websockets.ConnectionClosed) as e:
                    self._pending.pop(req_id, None)
                    error = e
                else:
                    if "error" in resp:
                        raise RpcError(f"{method}: {resp['error']}")
                    return resp["result"]
            if attempt == self.retries:
                raise RpcError(f"{method} failed after {attempt + 1} attempts: {error!r}")
            wait = 2 ** attempt
            log.warning("%s: %r, retrying in %ss", method, error, wait)
            await asyncio.sleep(wait)
            try:
                await self._reconnect(gen)
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
                log.warning("reconnect to %s failed: %s", redact_url(self.url),
                            type(e).__name__)

    def stats(self) -> str:
        methods = ", ".join(f"{m}={n}" for m, n in sorted(self.by_method.items()))
        return f"{self.calls} RPC calls ({methods}), {self.bytes_in / 1e6:.2f} MB received"

