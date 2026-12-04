"""JSON-RPC to a subtensor node over HTTP(S) or WebSocket (ws/wss), standard library only.

A substrate node serves both on the same port (9944), so `http://127.0.0.1:9944` and
`ws://127.0.0.1:9944` reach the same thing. Batches are sent as one JSON array, which both
transports accept. Usage counters are kept for the logs.
"""
from __future__ import annotations

import base64
import collections
import json
import os
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request


class RpcError(Exception):
    pass


def mask_url(url: str) -> str:
    """scheme://host:port only, so a key in a paid node URL never reaches a log."""
    u = urllib.parse.urlsplit(url)
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme}://{u.hostname}{port}"


class _WebSocket:
    """A minimal RFC 6455 client: text frames out (masked), text/continuation frames in."""

    def __init__(self, url: str, timeout: float):
        u = urllib.parse.urlsplit(url)
        secure = u.scheme == "wss"
        port = u.port or (443 if secure else 80)
        raw = socket.create_connection((u.hostname, port), timeout=timeout)
        if secure:
            ctx = ssl.create_default_context()
            raw = ctx.wrap_socket(raw, server_hostname=u.hostname)
        self.sock = raw
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        host = u.hostname if not u.port else f"{u.hostname}:{u.port}"
        req = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RpcError("websocket handshake: connection closed")
            head += chunk
        head, self._buf = head.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            raise RpcError(f"websocket handshake failed: {status.decode(errors='replace')}")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise RpcError("websocket closed by node")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_text(self, text: str) -> None:
        payload = text.encode()
        n = len(payload)
        header = bytearray([0x81])
        if n < 126:
            header.append(0x80 | n)
        elif n < 1 << 16:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        # XOR mask via big-int arithmetic: fast enough for request sizes.
        m = (mask * (n // 4 + 1))[:n]
        masked = (int.from_bytes(payload, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big") if n else b""
        self.sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        parts = []
        while True:
            b0, b1 = self._recv_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                (n,) = struct.unpack(">H", self._recv_exact(2))
            elif n == 127:
                (n,) = struct.unpack(">Q", self._recv_exact(8))
            if b1 & 0x80:
                mask = self._recv_exact(4)
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(self._recv_exact(n)))
            else:
                data = self._recv_exact(n)
            if opcode == 0x9:  # ping -> pong
                self._send_control(0xA, data)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                raise RpcError("websocket closed by node")
            parts.append(data)
            if fin:
                return b"".join(parts).decode()

    def readable(self, timeout: float) -> bool:
        """True when a frame is waiting (buffered here, in TLS, or on the socket)."""
        if self._buf:
            return True
        pending = getattr(self.sock, "pending", None)
        if pending is not None and pending():
            return True
        r, _, _ = select.select([self.sock], [], [], timeout)
        return bool(r)

    def _send_control(self, opcode: int, data: bytes) -> None:
        mask = os.urandom(4)
        body = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        self.sock.sendall(bytes([0x80 | opcode, 0x80 | len(data)]) + mask + body)

    @staticmethod
    def _backoff(err, attempt: int) -> float:
        """Seconds before a retry: a node that rate-limits (HTTP 429, as the public
        endpoints do) is given its Retry-After or a growing pause, other faults a short one."""
        code = getattr(err, "code", None)
        if code == 429 or "429" in str(err):
            try:
                return min(float(err.headers.get("Retry-After")), 60.0)
            except (AttributeError, TypeError, ValueError):
                return min(5.0 * 2 ** attempt, 60.0)
        return min(2.0 * (attempt + 1), 5.0)

    def close(self) -> None:
        try:
            self._send_control(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class Rpc:
    """call() and batch() over http(s):// or ws(s)://; reconnects a broken websocket once."""

    def __init__(self, url: str, timeout: float = 60.0, retries: int = 3):
        self.url = url
        self.timeout = timeout
        self.retries = retries
        self.scheme = urllib.parse.urlsplit(url).scheme
        if self.scheme not in ("http", "https", "ws", "wss"):
            raise ValueError(f"node URL must be http(s):// or ws(s)://, got {mask_url(url)}")
        self._ws: _WebSocket | None = None
        self._notes: collections.deque = collections.deque()  # subscription pushes
        self._id = 0
        self._lock = threading.Lock()
        self.requests = 0  # round trips
        self.calls = 0  # JSON-RPC calls inside them
        self.bytes_in = 0

    # -- transport -------------------------------------------------------------------
    def _send(self, body: str) -> str:
        if self.scheme in ("http", "https"):
            req = urllib.request.Request(
                self.url, data=body.encode(), headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode()
        if self._ws is None:
            self._ws = _WebSocket(self.url, self.timeout)
        self._ws.send_text(body)
        while True:
            text = self._ws.recv_text()
            # a subscription push can arrive before our answer: keep it for next_push()
            if text.startswith('{"jsonrpc":"2.0","method"') or '"subscription"' in text[:200]:
                msg = json.loads(text)
                if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                    self._notes.append(msg)
                    self.bytes_in += len(text)
                    continue
            return text

    def _roundtrip(self, payload) -> object:
        body = json.dumps(payload)
        last = None
        for attempt in range(self.retries + 1):
            try:
                with self._lock:
                    text = self._send(body)
                self.requests += 1
                self.bytes_in += len(text)
                return json.loads(text)
            except (OSError, RpcError, json.JSONDecodeError, urllib.error.URLError) as e:
                last = e
                self.close()
                if attempt < self.retries:
                    time.sleep(self._backoff(e, attempt))
        raise RpcError(f"node {mask_url(self.url)} unreachable: {last}")

    def close(self) -> None:
        if self._ws is not None:
            self._ws.close()
            self._ws = None
        self._notes.clear()

    # -- subscriptions (WebSocket only) -------------------------------------------------
    def subscribe(self, method: str, params: list | None = None) -> str:
        if self.scheme not in ("ws", "wss"):
            raise RpcError("subscriptions need a ws:// or wss:// node URL")
        return self.call(method, params or [])

    def next_push(self, timeout: float):
        """The next subscription push (its params.result), or None after `timeout` s."""
        if self._notes:
            return self._notes.popleft()["params"]["result"]
        if self._ws is None:
            raise RpcError("websocket closed")
        try:
            if not self._ws.readable(timeout):
                return None
            with self._lock:
                text = self._ws.recv_text()
        except OSError as e:
            self.close()
            raise RpcError(f"websocket: {e}")
        self.bytes_in += len(text)
        msg = json.loads(text)
        if isinstance(msg, dict) and "params" in msg:
            return msg["params"]["result"]
        return None

    # -- API -------------------------------------------------------------------------
    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def call(self, method: str, params: list | None = None):
        return self.batch([(method, params or [])])[0]

    def batch(self, calls: list[tuple[str, list]], chunk: int = 500) -> list:
        """Run calls as JSON-RPC batches (at most `chunk` per request); results in order."""
        out: list = []
        for start in range(0, len(calls), chunk):
            part = calls[start : start + chunk]
            reqs = [
                {"jsonrpc": "2.0", "id": self._next_id(), "method": m, "params": p} for m, p in part
            ]
            resp = self._roundtrip(reqs if len(reqs) > 1 else reqs[0])
            if isinstance(resp, dict):
                resp = [resp]
            by_id = {r.get("id"): r for r in resp}
            self.calls += len(reqs)
            for r in reqs:
                got = by_id.get(r["id"])
                if got is None:
                    raise RpcError(f"{r['method']}: no answer")
                if "error" in got:
                    raise RpcError(f"{r['method']}: {got['error']}")
                out.append(got["result"])
        return out

    def usage(self) -> dict:
        return {"requests": self.requests, "calls": self.calls, "bytes": self.bytes_in}
