"""JSON-RPC batches over HTTP POST, with request pacing, retries and counters."""

import http.client
import json
import logging
import time
import urllib.error
import urllib.request

from . import __version__

USER_AGENT = f"dtaostats-python/{__version__}"
TIMEOUT = 60
REQUEST_SPACING = 2.0  # seconds per JSON-RPC request before the next POST: at most 0.5 requests/s
RETRY_DELAYS = (4, 8)  # capped exponential backoff: at most three attempts per POST

log = logging.getLogger(__name__)


class RpcError(RuntimeError):
    """The node gave no usable answer; the run fails."""


class RateLimited(RpcError):
    """HTTP 403 or 429: the run stops and nothing is re-sent."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the 3xx answer comes back as an HTTPError and the client refuses it


# No redirect is followed and no *_proxy variable is honoured: every POST goes to NODE_URL itself.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def http_post(url, body):
    """POST a JSON body; return (HTTP status, response bytes)."""
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}
    )
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class Client:
    """Sends JSON-RPC batches; counts POSTs, requests, bytes and HTTP time (retries included).

    Keep one Client for the whole process: its pacing window then carries from one run to the next.
    """

    def __init__(self, url, post=http_post, clock=time.monotonic, sleep=time.sleep):
        self.url = url
        self.post = post
        self.clock = clock
        self.sleep = sleep
        self.posts = self.requests = self.bytes_up = self.bytes_down = 0
        self.http_seconds = 0.0
        self._ready_at = float("-inf")

    def counters(self):
        """The running totals; a run's own numbers are the difference of two calls."""
        return {
            "calls": self.posts,
            "requests": self.requests,
            "bytes_up": self.bytes_up,
            "bytes_down": self.bytes_down,
            "http_seconds": self.http_seconds,
        }

    def call(self, method, *params):
        return self.batch([(method, list(params))])[0]

    def batch(self, calls):
        """Send [(method, params), ...] in one POST; return the results in call order."""
        body = json.dumps(
            [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(calls)]
        ).encode()
        return _results(calls, self._send(body, len(calls)))

    def _send(self, body, count):
        for delay in (*RETRY_DELAYS, None):
            wait = self._ready_at - self.clock()
            if wait > 0:
                self.sleep(wait)
            self._ready_at = self.clock() + count * REQUEST_SPACING
            self.posts += 1
            self.requests += count
            self.bytes_up += len(body)
            started = self.clock()
            try:
                status, raw = self.post(self.url, body)
            except (OSError, http.client.HTTPException) as error:
                problem = f"{type(error).__name__}: {error}"
            else:
                self.bytes_down += len(raw)
                if status == 200:
                    return raw
                if status in (403, 429):
                    raise RateLimited(f"HTTP {status} from the node")
                if 300 <= status < 400:
                    raise RpcError(f"HTTP {status} from the node: redirects are not followed")
                if status < 500:
                    raise RpcError(f"HTTP {status} from the node")
                problem = f"HTTP {status}"
            finally:
                self.http_seconds += self.clock() - started
            if delay is None:
                raise RpcError(f"{problem}; gave up after {len(RETRY_DELAYS) + 1} attempts")
            self._ready_at = max(self._ready_at, self.clock() + delay)
            log.warning("POST failed (%s); retry in %.0f s", problem, self._ready_at - self.clock())


def _results(calls, raw):
    try:
        answers = json.loads(raw)
    except ValueError as error:
        raise RpcError(f"answer is not JSON: {error}") from None
    if not isinstance(answers, list):
        raise RpcError(f"answer is not a batch: {str(answers)[:200]}")
    by_id = {answer.get("id"): answer for answer in answers if isinstance(answer, dict)}
    results = []
    for i, (method, _) in enumerate(calls):
        answer = by_id.get(i, {})
        if "result" not in answer:
            raise RpcError(f"{method} failed: {answer.get('error', 'no answer')}")
        results.append(answer["result"])
    return results
