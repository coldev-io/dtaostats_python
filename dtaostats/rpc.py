"""Minimal JSON-RPC client for a subtensor node, standard library only.

Substrate nodes serve HTTP and WebSocket JSON-RPC on the same port, so plain
HTTP POST is enough for everything this project needs. One keep-alive
connection is reused for all calls.
"""

from __future__ import annotations

import base64
import http.client
import json
import logging
import time
from urllib.parse import unquote, urlsplit

log = logging.getLogger(__name__)

_SCHEME_ALIASES = {"ws": "http", "wss": "https"}
_DEFAULT_PORTS = {"http": 80, "https": 443}

# Bounds on the waiting time a busy node may ask for, and the time assumed if it names none.
MIN_WAIT, DEFAULT_WAIT, MAX_WAIT = 0.5, 10.0, 120.0
BUSY_PATIENCE = 600.0  # one call waits this long in all for a busy node, then gives up
BUSY_LOG_SECONDS = 60.0  # a node that stays busy is mentioned this often, not at every wait


class RpcError(Exception):
    """The node answered with a JSON-RPC error object."""


class NodeUnavailable(Exception):
    """The node could not be reached after all retries."""


class NodeBusy(NodeUnavailable):
    """The node, or a gateway in front of it, turns the request away for now: come back in `seconds`."""

    def __init__(self, seconds: float, reason: str):
        super().__init__(reason)
        self.seconds = seconds


class NodeClient:
    """Blocking JSON-RPC client bound to one node URL.

    A node, or a gateway in front of it, may turn a request away for load,
    naming a waiting time or not. With `wait_when_busy` the wait is sat out
    here and the call tried again, for up to `BUSY_PATIENCE` seconds in all;
    without, `NodeBusy` goes to a caller that has other things to do meanwhile.
    """

    def __init__(self, url: str, timeout: float = 60.0, retries: int = 5, wait_when_busy: bool = True):
        parts = urlsplit(url)
        scheme = _SCHEME_ALIASES.get(parts.scheme, parts.scheme)
        if scheme not in _DEFAULT_PORTS or not parts.hostname:
            raise ValueError("not a ws://, wss://, http:// or https:// address")
        self.url = url
        self._scheme = scheme
        self._host = parts.hostname
        self._port = parts.port or _DEFAULT_PORTS[scheme]
        # A hosted node may take its key in the query string or as user and password.
        self._path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        self._headers = {"Content-Type": "application/json"}
        if parts.username:
            login = f"{unquote(parts.username)}:{unquote(parts.password or '')}".encode()
            self._headers["Authorization"] = "Basic " + base64.b64encode(login).decode()
        self._timeout = timeout
        self._retries = retries
        self._wait_when_busy = wait_when_busy
        self._conn: http.client.HTTPConnection | None = None
        self._next_id = 0
        self._waits = 0  # since the last log line about a busy node
        self._waited = 0.0
        self._busy_logged: float | None = None
        self.calls = 0  # number of requests sent, for load accounting in the logs

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def call(self, method: str, params: list | None = None):
        """Call `method` and return its result, retrying on transport failures."""
        self._next_id += 1
        body = json.dumps(
            {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or []},
            separators=(",", ":"),
        ).encode()
        waited = 0.0
        while True:
            try:
                reply = self._send(method, body)
            except NodeBusy as busy:
                if not self._wait_when_busy or waited + busy.seconds > BUSY_PATIENCE:
                    raise
                waited += busy.seconds
                self._wait_as_asked(busy)
                continue
            if "error" in reply:
                raise RpcError(f"{method}: {reply['error']}")
            return reply.get("result")

    def _send(self, method: str, body: bytes) -> dict:
        """Post `body` and return the reply, trying again after a transport failure."""
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            if attempt > 1:  # the first retry is immediate: an idle connection may just have been closed
                time.sleep(min(2.0 ** (attempt - 2), 10.0))
            try:
                return self._post(body)
            except (OSError, http.client.HTTPException, ValueError) as error:
                last_error = error
                log.debug("rpc %s failed (attempt %d): %s", method, attempt + 1, error)
                self.close()
        raise NodeUnavailable(f"{type(last_error).__name__}: {last_error}")

    def _wait_as_asked(self, busy: NodeBusy) -> None:
        """Sit out the time a busy node asks for, saying so once and then once a minute."""
        now = time.monotonic()
        if self._busy_logged is None or now - self._busy_logged >= 2.0 * BUSY_LOG_SECONDS:
            log.info("node busy (%s); waiting %g s", busy, busy.seconds)
            self._busy_logged, self._waits, self._waited = now, 0, 0.0
        elif now - self._busy_logged >= BUSY_LOG_SECONDS:
            log.info("node still busy: waited %d times, %.0f s in all, since the last such line", self._waits, self._waited)
            self._busy_logged, self._waits, self._waited = now, 0, 0.0
        self._waits += 1
        self._waited += busy.seconds
        time.sleep(busy.seconds)

    def _post(self, body: bytes) -> dict:
        if self._conn is None:
            factory = (
                http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
            )
            self._conn = factory(self._host, self._port, timeout=self._timeout)
        self.calls += 1
        self._conn.request("POST", self._path, body, self._headers)
        response = self._conn.getresponse()
        payload = response.read()
        if response.status == 429:
            raise NodeBusy(_wait(response.getheader("Retry-After"), _parsed(payload)), "HTTP 429")
        if response.status != 200:
            raise http.client.HTTPException(f"HTTP {response.status}: {payload[:200]!r}")
        reply = json.loads(payload)
        if not isinstance(reply, dict):
            raise ValueError(f"not a JSON-RPC reply: {payload[:200]!r}")
        # A request turned away for load arrives as a JSON-RPC error, too.
        error = reply.get("error")
        if isinstance(error, dict) and _turned_away(error):
            raise NodeBusy(_wait(None, error.get("data")), str(error.get("message", "busy")))
        return reply

    # Convenience wrappers for the handful of methods used.

    def head_hash(self, finalized: bool = False) -> str:
        return self.call("chain_getFinalizedHead" if finalized else "chain_getBlockHash")

    def block_hash(self, number: int) -> str:
        block_hash = self.call("chain_getBlockHash", [number])
        if block_hash is None:
            raise RpcError(f"block {number} is unknown to the node")
        return block_hash

    def keys(self, prefix: str, at: str, page: int = 1000) -> list[str]:
        """All storage keys under `prefix` at block `at`."""
        found: list[str] = []
        start = None
        while True:
            batch = self.call("state_getKeysPaged", [prefix, page, start, at])
            found.extend(batch)
            if len(batch) < page:
                return found
            start = batch[-1]

    def storage(self, keys: list[str], at: str) -> dict[str, str | None]:
        """Values of `keys` at block `at`, in one request."""
        changes = self.call("state_queryStorageAt", [keys, at])
        return dict(changes[0]["changes"]) if changes else {}


def loggable(url: str) -> str:
    """`url` without what may be a secret: its user, password and query string."""
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rpartition("@")[2], query="", fragment="").geturl()


def _parsed(payload: bytes) -> object:
    try:
        return json.loads(payload)
    except ValueError:
        return None


def _turned_away(error: dict) -> bool:
    """Whether a JSON-RPC error is about load and not about the request.

    Gateways name a waiting time, a limit that was exceeded, or a request
    they gave up waiting for; a node's own limiter answers "RPC rate limit
    exceeded", and its server "Server is busy, try again later".
    """
    data = error.get("data")
    said = f"{error.get('message', '')} {data if isinstance(data, str) else ''}".lower()
    return _asked(data) is not None or any(word in said for word in ("limit exceeded", "timeout", "is busy"))


def _asked(fields: object) -> float | None:
    """The waiting time a reply's fields name, in seconds, or None if they name none."""
    if not isinstance(fields, dict):
        return None
    for name, unit in (("retry_after_seconds", 1.0), ("retry_after_ms", 0.001)):
        try:
            return float(fields[name]) * unit
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _wait(header: str | None, fields: object) -> float:
    """Seconds to wait before asking again: the `Retry-After` header, else the reply's own fields."""
    try:
        seconds = float(header) if header else _asked(fields)
    except ValueError:  # the header may also be a date
        seconds = None
    return min(max(DEFAULT_WAIT if seconds is None else seconds, MIN_WAIT), MAX_WAIT)
