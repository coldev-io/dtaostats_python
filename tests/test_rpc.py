import json
import logging
import urllib.request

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
        "posts": 1,
        "requests": 2,
        "bytes_up": len(json.dumps(script.bodies[0]).encode()),
        "bytes_down": len(json.dumps(answers).encode()),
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


def test_http_post_sends_json_with_the_fixed_agent(monkeypatch):
    seen = {}

    class Response:
        status = 200

        def read(self):
            return b"[]"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        seen.update(method=request.get_method(), headers=dict(request.header_items()), body=request.data)
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert http_post("http://node.invalid", b"[]") == (200, b"[]")
    assert seen == {
        "method": "POST",
        "headers": {"Content-type": "application/json", "User-agent": f"dtaostats-python/{__version__}"},
        "body": b"[]",
    }
