"""A stand-in subtensor node for the offline tests: serves recorded blocks over HTTP and
WebSocket JSON-RPC on 127.0.0.1, the same answers the real node gave."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import socketserver
import struct
import threading

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def load_raw(block: int) -> dict:
    with gzip.open(os.path.join(FIXTURES, f"raw_{block}.json.gz")) as f:
        return json.load(f)


class FakeNode:
    def __init__(self, blocks: list[int]):
        self.blocks = {}
        self.by_number = {}
        for b in blocks:
            raw = load_raw(b)
            self.blocks[raw["hash"]] = raw
            self.by_number[b] = raw["hash"]
        self.head = max(blocks)
        self.push_blocks = sorted(blocks)  # headers pushed to a chain_subscribeFinalizedHeads
        self.calls: list[str] = []
        node = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                node._handle(self)

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def http_url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self):
        return f"ws://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # -- JSON-RPC ------------------------------------------------------------------------
    def answer(self, req: dict) -> dict:
        m, p = req["method"], req.get("params") or []
        self.calls.append(m)
        try:
            if m == "chain_getFinalizedHead":
                res = self.by_number[self.head]
            elif m == "chain_getHeader":
                res = self.blocks[p[0] if p else self.by_number[self.head]]["header"]
            elif m == "chain_getBlockHash":
                res = self.by_number.get(p[0])
            elif m == "state_getKeysPaged":
                prefix, count, start, h = p
                keys = sorted(k for k in self.blocks[h]["netuid_keys"] if k.startswith(prefix))
                if start:
                    keys = [k for k in keys if k > start]
                res = keys[:count]
            elif m == "state_queryStorageAt":
                keys, h = p
                st = self.blocks[h]["storage"]
                res = [{"block": h, "changes": [[k, st.get(k)] for k in keys]}]
            elif m == "chain_subscribeFinalizedHeads":
                res = "sub1"
            elif m == "state_getRuntimeVersion":
                res = self.blocks[p[0] if p else self.by_number[self.head]]["runtime"]
            else:
                return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": m}}
        except KeyError as e:
            return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": 4003, "message": f"unknown {e}"}}
        return {"jsonrpc": "2.0", "id": req["id"], "result": res}

    def _respond(self, body: bytes) -> bytes:
        payload = json.loads(body)
        if isinstance(payload, list):
            return json.dumps([self.answer(r) for r in payload]).encode()
        return json.dumps(self.answer(payload)).encode()

    def _handle(self, h):
        line = h.rfile.readline()
        if not line:
            return
        headers = {}
        while True:
            hl = h.rfile.readline().decode().strip()
            if not hl:
                break
            k, v = hl.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        if headers.get("upgrade", "").lower() == "websocket":
            acc = base64.b64encode(hashlib.sha1((headers["sec-websocket-key"] + GUID).encode()).digest())
            h.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
            h.wfile.flush()
            while True:
                head = h.rfile.read(2)
                if len(head) < 2:
                    return
                op = head[0] & 0x0F
                n = head[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", h.rfile.read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", h.rfile.read(8))[0]
                mask = h.rfile.read(4) if head[1] & 0x80 else b"\0\0\0\0"
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(h.rfile.read(n)))
                if op == 0x8:
                    return
                out = self._respond(data)
                self._ws_send(h, out)
                if b"chain_subscribeFinalizedHeads" in data:
                    for b in self.push_blocks:
                        note = {"jsonrpc": "2.0", "method": "chain_finalizedHead",
                                "params": {"subscription": "sub1",
                                           "result": self.blocks[self.by_number[b]]["header"]}}
                        self._ws_send(h, json.dumps(note).encode())
        else:
            n = int(headers.get("content-length", "0"))
            out = self._respond(h.rfile.read(n))
            h.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                          + str(len(out)).encode() + b"\r\nConnection: close\r\n\r\n" + out)
            h.wfile.flush()

    @staticmethod
    def _ws_send(h, out: bytes) -> None:
        ln = len(out)
        if ln < 126:
            hdr = bytes([0x81, ln])
        elif ln < 1 << 16:
            hdr = bytes([0x81, 126]) + struct.pack(">H", ln)
        else:
            hdr = bytes([0x81, 127]) + struct.pack(">Q", ln)
        h.wfile.write(hdr + out)
        h.wfile.flush()
