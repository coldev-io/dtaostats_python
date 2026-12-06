"""Minimal JSON-RPC client for a subtensor node over HTTP(S).

Substrate nodes answer JSON-RPC as plain HTTP POST on their RPC port, so the
standard library is enough. Every request is counted, so a run can report
exactly how much it asked of the node.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


class RpcError(RuntimeError):
    pass


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    try:
        return float(exc.headers.get("Retry-After", ""))
    except (TypeError, ValueError):
        return None


def http_url(url: str) -> str:
    """Accept ws:// and wss:// URLs too (same port serves both)."""
    if url.startswith("wss://"):
        return "https://" + url[len("wss://"):]
    if url.startswith("ws://"):
        return "http://" + url[len("ws://"):]
    return url


@dataclass
class RpcStats:
    requests: int = 0      # HTTP round trips
    calls: int = 0         # JSON-RPC calls (a batch counts each call)
    seconds: float = 0.0
    bytes_in: int = 0

    def summary(self) -> str:
        return (f"{self.requests} requests / {self.calls} calls, "
                f"{self.bytes_in / 1e6:.2f} MB, {self.seconds:.2f} s")


@dataclass
class Rpc:
    url: str
    timeout: float = 30.0
    retries: int = 3
    stats: RpcStats = field(default_factory=RpcStats)

    def __post_init__(self):
        self.url = http_url(self.url)

    def _post(self, payload) -> object:
        body = json.dumps(payload).encode()
        request = urllib.request.Request(
            self.url, data=body,
            headers={"Content-Type": "application/json", "User-Agent": "dtaostats"})
        delay = 2.0
        for attempt in range(1, self.retries + 1):
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                self.stats.requests += 1
                self.stats.bytes_in += len(raw)
                self.stats.seconds += time.monotonic() - started
                return json.loads(raw)
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and exc.code < 500:
                    raise RpcError(f"{self.url}: {exc}") from exc
                # Rate limited or node trouble: back off, honouring Retry-After.
                wait = _retry_after(exc) or delay * 5
                if attempt == self.retries:
                    raise RpcError(f"{self.url}: {exc}") from exc
                log.warning("rpc attempt %d/%d: %s, retrying in %.0f s",
                            attempt, self.retries, exc, wait)
                time.sleep(wait)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt == self.retries:
                    raise RpcError(f"{self.url}: {exc}") from exc
                log.warning("rpc attempt %d/%d failed (%s), retrying in %.0f s",
                            attempt, self.retries, exc, delay)
                time.sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")

    def call(self, method: str, params: list | None = None):
        self.stats.calls += 1
        reply = self._post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
        if "error" in reply:
            raise RpcError(f"{method}: {reply['error']}")
        return reply["result"]

    def batch(self, calls: list[tuple[str, list]]) -> list:
        """Several calls in one HTTP request; results in call order."""
        if not calls:
            return []
        self.stats.calls += len(calls)
        payload = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p}
                   for i, (m, p) in enumerate(calls)]
        replies = self._post(payload)
        by_id = {r["id"]: r for r in replies}
        out = []
        for i, (method, _) in enumerate(calls):
            reply = by_id.get(i)
            if reply is None or "error" in reply:
                raise RpcError(f"{method}: {reply and reply.get('error')}")
            out.append(reply["result"])
        return out

    # ------------------------------------------------------------ helpers --

    def block_hash(self, number: int | None = None) -> str:
        return self.call("chain_getBlockHash", [] if number is None else [number])

    def finalized_head(self) -> str:
        return self.call("chain_getFinalizedHead")

    def block_number(self, block_hash: str) -> int:
        return int(self.call("chain_getHeader", [block_hash])["number"], 16)

    def query_storage_at(self, keys: list[str], block_hash: str,
                         chunk: int = 1000) -> dict[str, str | None]:
        """Values of ``keys`` at ``block_hash``; absent keys map to None.

        Keys are sent in chunks of ``chunk`` per call, all chunks in one
        batched HTTP request.
        """
        chunks = [keys[i:i + chunk] for i in range(0, len(keys), chunk)]
        results = self.batch([("state_queryStorageAt", [c, block_hash]) for c in chunks])
        values: dict[str, str | None] = {k: None for k in keys}
        for result in results:
            for change_set in result:
                for key, value in change_set["changes"]:
                    values[key] = value
        return values

    def keys_paged(self, prefix: str, block_hash: str, page: int = 1000) -> list[str]:
        keys: list[str] = []
        start = None
        while True:
            params = [prefix, page, start, block_hash] if start else [prefix, page, prefix, block_hash]
            batch = self.call("state_getKeysPaged", params)
            keys.extend(batch)
            if len(batch) < page:
                return keys
            start = batch[-1]
