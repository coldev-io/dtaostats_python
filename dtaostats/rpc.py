"""JSON-RPC batches over HTTP POST, with request pacing, retries and counters."""

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import __version__

USER_AGENT = f"dtaostats-python/{__version__}"
TIMEOUT = 60
# The pacing floor: the public endpoints, by one domain rule (any port, any case): the default public entrypoint's
# own domain and every name under it, matched whole or after a dot. Every other host (loopback, private, a compose
# service name, any other name) is paced by the REQUEST_SPACING setting as given.
PUBLIC_ENTRYPOINT = "entrypoint-finney.opentensor.ai"
PUBLIC_DOMAIN = PUBLIC_ENTRYPOINT.split(".", 1)[1]
PUBLIC_SPACING = 2.0  # seconds per request at least on a public endpoint: at most 0.5 requests/s
RETRY_DELAYS = (4, 8)  # capped exponential backoff: at most three attempts per POST

log = logging.getLogger(__name__)


class RpcError(RuntimeError):
    """The node gave no usable answer; the run fails."""


class RateLimited(RpcError):
    """HTTP 403 or 429: the run stops and nothing is re-sent."""


class Stopped(Exception):
    """The stop flag is set: the client sends no new request and no retry (a request in flight may finish)."""


def public(url):
    """True when the URL's host is PUBLIC_DOMAIN or a name under it: the parsed host, lower case, one trailing dot
    cut (the same name in DNS), matched whole or after a dot; never a bare suffix or a substring."""
    host = (urlsplit(url).hostname or "").removesuffix(".")
    return host == PUBLIC_DOMAIN or host.endswith("." + PUBLIC_DOMAIN)


def effective_spacing(url, setting):
    """The seconds per request a client to this URL keeps: the setting, raised to PUBLIC_SPACING on a public
    endpoint (a floor, so a larger setting stands)."""
    return max(setting, PUBLIC_SPACING) if public(url) else setting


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

    Keep one Client for the whole process: its pacing window then carries from one run to the next. `spacing` is
    the REQUEST_SPACING setting; the client keeps effective_spacing(url, spacing). `stop` (a threading.Event, or
    None): once it is set, no POST and no retry is sent (Stopped instead), and the default sleep, stop.wait, ends at
    once; so after a stop only a POST already in flight goes on, for at most TIMEOUT seconds.
    """

    def __init__(self, url, spacing=0.0, post=http_post, clock=time.monotonic, sleep=None, stop=None):
        self.url = url
        self.spacing = effective_spacing(url, spacing)
        self.post = post
        self.clock = clock
        self.stop = stop
        self.sleep = sleep or (time.sleep if stop is None else stop.wait)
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

    def stopped(self):
        return self.stop is not None and self.stop.is_set()

    def ready_in(self):
        """The seconds until the pacing lets the next POST go (0 when it may go now)."""
        return max(0.0, self._ready_at - self.clock())

    def call(self, method, *params, retry=True):
        return self.batch([(method, list(params))], retry)[0]

    def batch(self, calls, retry=True):
        """Send [(method, params), ...] in one POST; return the results in call order. retry=False: one attempt
        (the loop's look at the head: the loop's backoff is its retry)."""
        body = json.dumps(
            [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(calls)]
        ).encode()
        return _results(calls, self._send(body, len(calls), retry))

    def _send(self, body, count, retry):
        delays = (*RETRY_DELAYS, None) if retry else (None,)
        for delay in delays:
            wait = self._ready_at - self.clock()
            if wait > 0:
                self.sleep(wait)
            if self.stopped():
                raise Stopped("stopped: no new request")
            self._ready_at = self.clock() + count * self.spacing
            self.posts += 1
            self.requests += count
            self.bytes_up += len(body)
            started = self.clock()
            try:
                status, raw = self.post(self.url, body)
            except (OSError, http.client.HTTPException) as error:
                if isinstance(error, urllib.error.URLError) and isinstance(error.reason, Exception):
                    error = error.reason  # urlopen wraps the socket's error: name that one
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
                attempts = len(delays)
                raise RpcError(f"{problem}; gave up after {attempts} attempt{'s' if attempts > 1 else ''}")
            if self.stopped():
                raise Stopped(f"stopped: no retry after {problem}")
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
