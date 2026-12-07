"""JSON-RPC to a subtensor node over HTTP, standard library only.

Substrate nodes answer HTTP POST on the same port as their websocket
(9944), so `ws://` URLs are accepted and rewritten to `http://`.
"""

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("dtaostats.rpc")


class RpcError(RuntimeError):
    pass


class Node:
    def __init__(self, url: str, timeout: float = 30.0):
        if url.startswith("ws://"):
            url = "http://" + url[5:]
        elif url.startswith("wss://"):
            url = "https://" + url[6:]
        self.url = url
        self.timeout = timeout
        self.calls = 0          # HTTP requests made (a batch counts once)
        self.bytes = 0          # response bytes received
        self._id = 0

    def _post(self, payload, attempts=5):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.url, data=data, headers={"Content-Type": "application/json"})
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                break
            except urllib.error.HTTPError as e:
                # A busy node (429) or a proxy hiccup (5xx): back off and retry; anything else is final.
                if e.code != 429 and e.code < 500 or attempt == attempts - 1:
                    raise
                wait = float(e.headers.get("Retry-After") or 2 ** attempt)
                log.warning("node answered HTTP %d; retrying in %.0f s", e.code, wait)
                time.sleep(min(wait, 30.0))
            except (urllib.error.URLError, ConnectionError) as e:
                if attempt == attempts - 1:
                    raise
                log.warning("node connection failed (%s); retrying in %d s", e, 2 ** attempt)
                time.sleep(2 ** attempt)
        self.calls += 1
        self.bytes += len(body)
        return json.loads(body)

    def call(self, method: str, *params):
        self._id += 1
        out = self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)})
        if "error" in out:
            raise RpcError(f"{method}: {out['error']}")
        return out["result"]

    def batch(self, calls):
        """Run [(method, params), ...] in one HTTP request; results in the same order."""
        if not calls:
            return []
        payload = []
        for method, params in calls:
            self._id += 1
            payload.append({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)})
        out = self._post(payload)
        by_id = {o["id"]: o for o in out}
        results = []
        for p in payload:
            o = by_id[p["id"]]
            if "error" in o:
                raise RpcError(f"{p['method']}: {o['error']}")
            results.append(o["result"])
        return results

    # --- typed helpers ---------------------------------------------------

    def finalized_head(self) -> str:
        return self.call("chain_getFinalizedHead")

    def header(self, block_hash: str) -> dict:
        return self.call("chain_getHeader", block_hash)

    def block_hash(self, number: int) -> str:
        h = self.call("chain_getBlockHash", number)
        if h is None:
            raise RpcError(f"node has no block {number}")
        return h

    def metadata(self, block_hash: str) -> bytes:
        return bytes.fromhex(self.call("state_getMetadata", block_hash)[2:])

    def runtime_version(self, block_hash: str) -> dict:
        return self.call("state_getRuntimeVersion", block_hash)

    def storage_at(self, keys, block_hash: str, chunk: int = 2000):
        """Values for `keys` at one block: {key: hex or None}. One request per chunk of keys."""
        out = {}
        chunks = [keys[i:i + chunk] for i in range(0, len(keys), chunk)]
        results = self.batch([("state_queryStorageAt", (c, block_hash)) for c in chunks])
        for res in results:
            for change_set in res:
                for k, v in change_set["changes"]:
                    out[k] = v
        for k in keys:
            out.setdefault(k, None)
        return out

    def keys_paged(self, prefix: str, block_hash: str, page: int = 1000):
        """Every storage key under `prefix` at a block."""
        keys, start = [], None
        while True:
            params = (prefix, page, start, block_hash) if start else (prefix, page, prefix, block_hash)
            got = self.call("state_getKeysPaged", *params)
            keys.extend(got)
            if len(got) < page:
                return keys
            start = got[-1]


def wait_for_node(node: Node, retry_s: float = 5.0):
    """Block until the node answers, logging once per outage."""
    warned = False
    while True:
        try:
            return node.finalized_head()
        except (urllib.error.URLError, OSError, RpcError) as e:
            if not warned:
                log.warning("node %s not reachable (%s); retrying every %.0f s", node.url, e, retry_s)
                warned = True
            time.sleep(retry_s)
