import http.server
import json
import logging
import threading

import pytest

from dtaostats import __version__
from dtaostats.rpc import Client, RateLimited, RpcError, http_post


class Script:
    """A transport that plays back one step per POST: (status, payload) or an exception."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.bodies = []

    def __call__(self, url, body):
        self.bodies.append(json.loads(body))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        status, payload = step
        return status, payload if isinstance(payload, bytes) else json.dumps(payload).encode()


def ok(*results):
    return 200, [{"jsonrpc": "2.0", "id": i, "result": result} for i, result in enumerate(results)]


def make_client(script, clock):
    return Client("http://node.invalid", post=script, clock=clock, sleep=clock.sleep)


def test_a_batch_is_one_post_and_keeps_call_order(clock):
    answers = [{"jsonrpc": "2.0", "id": 1, "result": "b"}, {"jsonrpc": "2.0", "id": 0, "result": "a"}]
    script = Script((200, answers))
    client = make_client(script, clock)
    assert client.batch([("first", []), ("second", [7])]) == ["a", "b"]
    assert script.bodies == [[
        {"jsonrpc": "2.0", "id": 0, "method": "first", "params": []},
        {"jsonrpc": "2.0", "id": 1, "method": "second", "params": [7]},
    ]]
    assert client.counters() == {
        "calls": 1,
        "requests": 2,
        "bytes_up": len(json.dumps(script.bodies[0]).encode()),
        "bytes_down": len(json.dumps(answers).encode()),
        "http_seconds": 0.0,
    }


@pytest.mark.parametrize("payload, message", [
    ([{"jsonrpc": "2.0", "id": 0, "error": {"code": -32000, "message": "boom"}}], "boom"),
    ([], "no answer"),
    ({"jsonrpc": "2.0", "id": None, "error": {"code": -32600}}, "not a batch"),
    (b"<html>", "not JSON"),
])
def test_an_unusable_answer_fails_without_retry(clock, payload, message):
    client = make_client(Script((200, payload)), clock)
    with pytest.raises(RpcError, match=message):
        client.call("chain_getFinalizedHead")
    assert client.posts == 1


def test_server_and_network_errors_are_retried_with_backoff(clock, caplog):
    client = make_client(Script((503, b""), ConnectionResetError("reset"), ok("0xhead")), clock)
    assert client.call("chain_getFinalizedHead") == "0xhead"
    assert clock.sleeps == [4, 8]
    assert (client.posts, client.requests) == (3, 3)
    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.WARNING]


def test_gives_up_after_three_attempts(clock):
    client = make_client(Script((502, b""), (502, b""), (502, b"")), clock)
    with pytest.raises(RpcError, match="3 attempts"):
        client.call("chain_getFinalizedHead")
    assert client.posts == 3


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_stop_at_once(clock, status):
    client = make_client(Script((status, b"slow down")), clock)
    with pytest.raises(RateLimited):
        client.call("chain_getFinalizedHead")
    assert (client.posts, clock.sleeps) == (1, [])


def test_other_client_errors_are_not_retried(clock):
    client = make_client(Script((400, b"")), clock)
    with pytest.raises(RpcError, match="HTTP 400"):
        client.call("chain_getFinalizedHead")
    assert client.posts == 1


def test_posts_are_spaced_two_seconds_per_request(clock):
    client = make_client(Script(ok(1, 2, 3), ok(4), ok(5)), clock)
    client.batch([("a", []), ("b", []), ("c", [])])
    client.call("d")
    client.call("e")
    assert clock.sleeps == [6.0, 2.0]


def test_http_seconds_count_only_the_time_inside_the_post(clock):
    def post(url, body):
        clock.now += 0.25
        return ok("0xhead")[0], json.dumps(ok("0xhead")[1]).encode()

    client = Client("http://node.invalid", post=post, clock=clock, sleep=clock.sleep)
    client.call("chain_getFinalizedHead")
    client.call("chain_getFinalizedHead")
    assert clock.sleeps == [1.75]
    assert client.counters()["http_seconds"] == 0.5


class Loopback:
    """A one-thread HTTP server on 127.0.0.1 that answers every POST with one fixed reply."""

    def __init__(self, status, body=b"[]", headers=()):
        seen = self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, dict(self.headers), self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/rpc"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def loopback():
    servers = []

    def start(*args, **kwargs):
        servers.append(Loopback(*args, **kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


def test_http_post_sends_json_with_the_fixed_agent(loopback):
    server = loopback(200, b"[]")
    assert http_post(server.url, b"[]") == (200, b"[]")
    [(path, headers, body)] = server.seen
    assert (path, body) == ("/rpc", b"[]")
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"] == f"dtaostats-python/{__version__}"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_refused_and_not_followed(loopback, clock, status):
    target = loopback(200, json.dumps(ok("0xhead")[1]).encode())
    server = loopback(status, b"", headers=[("Location", target.url)])
    client = Client(server.url, clock=clock, sleep=clock.sleep)
    with pytest.raises(RpcError, match=f"HTTP {status} .*redirects are not followed"):
        client.call("chain_getFinalizedHead")
    assert (len(server.seen), len(target.seen), client.posts) == (1, 0, 1)
