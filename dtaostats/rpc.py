"""Minimal Substrate JSON-RPC client over HTTP (standard library only)."""
import json
import logging
import time
import urllib.request

log = logging.getLogger(__name__)


class RpcError(Exception):
    pass


class Rpc:
    def __init__(self, url: str, timeout: float = 60, retries: int = 3):
        # Substrate nodes answer HTTP JSON-RPC on the same port as websockets.
        self.url = url.replace('wss://', 'https://').replace('ws://', 'http://')
        self.timeout, self.retries = timeout, retries
        self.calls = 0  # requests sent (a batch counts once)

    def _post(self, payload):
        data = json.dumps(payload).encode()
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(self.url, data, {'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    self.calls += 1
                    return json.load(r)
            except (OSError, ValueError) as e:
                if attempt == self.retries - 1:
                    raise RpcError(f'{self.url}: {e}') from e
                log.warning('rpc %s failed (%s), retrying', self.url, e)
                time.sleep(2 ** attempt)

    def call(self, method: str, *params):
        r = self._post({'id': 1, 'jsonrpc': '2.0', 'method': method, 'params': list(params)})
        if 'error' in r:
            raise RpcError(f'{method}: {r["error"]}')
        return r['result']

    def batch(self, calls):
        """[(method, params), ...] -> results in the same order, one HTTP request."""
        if not calls:
            return []
        payload = [{'id': i, 'jsonrpc': '2.0', 'method': m, 'params': list(p)} for i, (m, p) in enumerate(calls)]
        results = {r['id']: r for r in self._post(payload)}
        out = []
        for i, (m, _) in enumerate(calls):
            r = results[i]
            if 'error' in r:
                raise RpcError(f'{m}: {r["error"]}')
            out.append(r['result'])
        return out
