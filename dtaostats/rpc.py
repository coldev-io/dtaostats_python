"""JSON-RPC over HTTP(S) with batching and retries (stdlib only)."""

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)


def redact(url: str) -> str:
    """scheme://host:port only, so credentials in a node URL never reach the logs."""
    scheme, _, rest = url.partition("://")
    host = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    return f"{scheme}://{host}" if rest else url


class RpcError(RuntimeError):
    pass


class Rpc:
    """A node's RPC endpoint. ws(s):// URLs are used over http(s)://."""

    def __init__(self, url: str, timeout: float = 60.0, retries: int = 5):
        self.url = url.replace("wss://", "https://", 1).replace("ws://", "http://", 1)
        self.timeout, self.retries = timeout, retries
        self.calls = 0  # HTTP requests made, for logging
        self._id = 0

    def _post(self, payload):
        body = json.dumps(payload).encode()
        delay = 1.0
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
            try:
                self.calls += 1
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    raise RpcError(f"{redact(self.url)}: HTTP {e.code}") from None
                log.warning("node answered HTTP %s, retrying in %.0fs", e.code, delay)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt == self.retries:
                    raise RpcError(f"{redact(self.url)}: {e}") from None
                log.warning("node unreachable (%s), retrying in %.0fs", e, delay)
            time.sleep(delay)
            delay = min(delay * 2, 30.0)
        raise RpcError("unreachable")

    def call(self, method: str, params=None):
        self._id += 1
        reply = self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or []})
        if "error" in reply:
            raise RpcError(f"{method}: {reply['error']}")
        return reply["result"]

    def batch(self, requests):
        """Several calls in one HTTP request; results in request order."""
        if not requests:
            return []
        payload = []
        for method, params in requests:
            self._id += 1
            payload.append({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        replies = {r["id"]: r for r in self._post(payload)}
        results = []
        for item in payload:
            reply = replies.get(item["id"], {})
            if "error" in reply or "result" not in reply:
                raise RpcError(f"{item['method']}: {reply.get('error', 'no result')}")
            results.append(reply["result"])
        return results
