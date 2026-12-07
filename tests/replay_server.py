"""Serve the recorded node answers (tests/fixtures/blocks.json.gz) as a JSON-RPC node on
loopback, so the program can run with no network at all:

    docker run --rm --network none -v "$PWD/tests:/tests:ro" --entrypoint sh dtaostats -c \
      'python /tests/replay_server.py & sleep 1;
       python -m dtaostats --node http://127.0.0.1:9944 once --at 9668346 --stdout'
"""

import gzip
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "blocks.json.gz")

with gzip.open(FIXTURE, "rt") as f:
    LOG = json.load(f)


def answer(req):
    key = json.dumps([req["method"], req["params"]], separators=(",", ":"))
    if key not in LOG:
        return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "not recorded"}}
    return {"jsonrpc": "2.0", "id": req["id"], "result": LOG[key]}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        out = [answer(r) for r in payload] if isinstance(payload, list) else answer(payload)
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9944
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
