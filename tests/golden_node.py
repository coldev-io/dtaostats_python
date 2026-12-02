"""A loopback JSON-RPC node that answers from the recorded answers at golden block 2 (tests/fakes.FakeNode), so the
real program can run offline, with its real pacing and logs (README, Logs):

    python -m tests.golden_node 8765 &
    NODE_URL=http://127.0.0.1:8765 OUT_DIR=out python -m dtaostats --once --selfcheck-netuid 72
"""

import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from .fakes import FakeNode


def serve(port):
    node = FakeNode()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            status, answer = node(None, self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    serve(int(sys.argv[1]))
