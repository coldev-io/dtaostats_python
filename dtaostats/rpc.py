"""Bounded HTTP JSON-RPC; every state request carries an explicit block hash."""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

LOG = logging.getLogger(__name__)


class RpcError(RuntimeError):
    pass


class Rpc:
    def __init__(self, endpoint, timeout=30, batch_size=32):
        if urllib.parse.urlparse(endpoint).scheme not in ("http", "https"):
            raise ValueError("Use an HTTP(S) archive RPC endpoint")
        if not 1 <= batch_size <= 256:
            raise ValueError("batch size must be 1..256")
        self.endpoint, self.timeout, self.batch_size = endpoint, timeout, batch_size
        self.requests = self.bytes_received = 0

    def call(self, method, params):
        return self.batch([(method, params)])[0]

    def batch(self, calls):
        results = []
        for offset in range(0, len(calls), self.batch_size):
            part = calls[offset:offset + self.batch_size]
            body = [{"jsonrpc": "2.0", "id": i, "method": method, "params": params}
                    for i, (method, params) in enumerate(part)]
            for attempt in range(3):
                try:
                    request = urllib.request.Request(self.endpoint, json.dumps(body).encode(),
                        {"Content-Type": "application/json", "User-Agent": "coldev-dtaostats/0.1"})
                    self.requests += 1
                    with urllib.request.urlopen(request, timeout=self.timeout) as response:
                        raw = response.read(64 * 1024 * 1024 + 1)
                    if len(raw) > 64 * 1024 * 1024:
                        raise RpcError("RPC response exceeds 64 MiB limit")
                    self.bytes_received += len(raw)
                    values = json.loads(raw)
                    if not isinstance(values, list):
                        raise RpcError(f"RPC did not return a batch response: {values}")
                    mapped = {item.get("id"): item for item in values}
                    if len(mapped) != len(body) or set(mapped) != set(range(len(body))):
                        raise RpcError("RPC returned duplicate/missing response IDs")
                    for i in range(len(body)):
                        item = mapped[i]
                        if "error" in item:
                            raise RpcError(f"{part[i][0]}: {item['error']}")
                        if "result" not in item:
                            raise RpcError("RPC result missing")
                        results.append(item["result"])
                    break
                except (urllib.error.URLError, TimeoutError) as error:
                    if attempt == 2:
                        raise RpcError(f"RPC unavailable after three attempts: {error}") from error
                    LOG.warning("RPC transport retry %d/2", attempt + 1)
                    time.sleep(2**attempt)
        return results

    def storage(self, keys, block_hash):
        result = {}
        for offset in range(0, len(keys), 256):
            part = keys[offset:offset + 256]
            values = self.call("state_queryStorageAt", [part, block_hash])
            if len(values) != 1 or values[0]["block"] != block_hash:
                raise RpcError("Storage response is not pinned to the requested block")
            changes = dict(values[0]["changes"])
            if set(changes) != set(part):
                raise RpcError("Storage response is incomplete")
            result.update(changes)
        return result

    def keys(self, storage_prefix, block_hash):
        result, start = [], None
        for _ in range(1024):
            page = self.call("state_getKeysPaged", [storage_prefix, 256, start, block_hash])
            if not isinstance(page, list) or len(page) > 256 or any(
                not key.startswith(storage_prefix) for key in page
            ):
                raise RpcError("Invalid paged storage keys")
            if page and start is not None and page[0] <= start:
                raise RpcError("Storage pagination did not advance")
            result.extend(page)
            if len(page) < 256:
                return result
            start = page[-1]
        raise RpcError("Storage pagination limit exceeded")
