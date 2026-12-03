"""The service loop survives a failed connection and skips blocks it has already written."""

import asyncio
import logging
import sys

import dtaostats.__main__ as main


class FakeReader:
    instances = 0
    heads = iter([100, 100, 101])

    def __init__(self, url):
        FakeReader.instances += 1
        self.url = url
        self.fail = FakeReader.instances == 1  # the first connection breaks
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def block_hash(self, block=None):
        if self.fail:
            raise ConnectionError("socket dropped")
        return next(FakeReader.heads), "0xhash"


def test_loop_reconnects_and_skips_unchanged_blocks(monkeypatch, caplog):
    runs = []

    async def fake_run_once(reader, block, save, block_hash=None, horizons=None):
        runs.append(block)
        return block

    monkeypatch.setattr(FakeReader, "instances", 0)  # other tests' readers count here too
    monkeypatch.setattr(FakeReader, "heads", iter([100, 100, 101]))
    monkeypatch.setattr(main, "ChainReader", FakeReader)
    monkeypatch.setattr(main, "run_once", fake_run_once)
    monkeypatch.setattr(main, "INTERVAL", 0)
    with caplog.at_level("INFO", logger="dtaostats"):
        asyncio.run(main.loop(iterations=4))
    assert FakeReader.instances == 2
    assert runs == [100, 101]
    assert "run failed: ConnectionError: socket dropped" in caplog.text


def run_with_error(monkeypatch, caplog, error):
    """One pass whose head read raises `error`; returns the 'run failed' record."""

    class Reader(FakeReader):
        async def block_hash(self, block=None):
            raise error

    monkeypatch.setattr(main, "ChainReader", Reader)
    monkeypatch.setattr(main, "INTERVAL", 0)
    with caplog.at_level("INFO", logger="dtaostats"):
        asyncio.run(main.loop(iterations=1))
    [record] = [r for r in caplog.records if r.getMessage().startswith("run failed")]
    return record


def test_network_errors_log_one_line(monkeypatch, caplog):
    record = run_with_error(monkeypatch, caplog, ConnectionResetError("reset by peer"))
    assert record.getMessage() == "run failed: ConnectionResetError: reset by peer; reconnecting next run"
    assert record.exc_info is None


def test_refused_handshake_is_a_network_error(monkeypatch, caplog):
    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response

    record = run_with_error(monkeypatch, caplog, InvalidStatus(Response(429, "Too Many Requests", Headers())))
    assert record.getMessage().startswith("run failed: InvalidStatus: server rejected WebSocket connection: HTTP 429")
    assert record.exc_info is None


def test_timeouts_say_timed_out(monkeypatch, caplog):
    record = run_with_error(monkeypatch, caplog, asyncio.TimeoutError())
    assert "TimeoutError: timed out;" in record.getMessage()
    assert record.exc_info is None


def test_other_errors_keep_the_traceback(monkeypatch, caplog):
    record = run_with_error(monkeypatch, caplog, KeyError())
    assert record.getMessage() == "run failed: KeyError: no message; reconnecting next run"
    assert record.exc_info and record.exc_info[0] is KeyError


def test_failed_close_does_not_end_the_loop(monkeypatch, caplog):
    class Reader(FakeReader):
        async def block_hash(self, block=None):
            raise ConnectionError("socket dropped")

        async def __aexit__(self, *exc):
            raise RuntimeError("close failed")

    monkeypatch.setattr(main, "ChainReader", Reader)
    monkeypatch.setattr(main, "INTERVAL", 0)
    with caplog.at_level("INFO", logger="dtaostats"):
        asyncio.run(main.loop(iterations=2))
    assert caplog.text.count("run failed: ConnectionError") == 2


def test_node_url_is_logged_without_its_key():
    assert main.safe_url("wss://user:secret@node.example.com:443/v2/KEY123?apikey=KEY456") == (
        "wss://node.example.com:443"
    )
    assert main.safe_url("wss://entrypoint-finney.opentensor.ai:443") == "wss://entrypoint-finney.opentensor.ai:443"
    assert main.safe_url("ws://[::1]:9944/") == "ws://[::1]:9944"
    assert main.safe_url("not a url KEY123") == "<node url hidden>"
    assert main.safe_url("wss://host:notaport/KEY123") == "<node url hidden>"


def test_run_line_and_tracebacks_hide_the_key(monkeypatch):
    url = "wss://node.example.com/v2/KEY123"
    monkeypatch.setattr(main, "NODE_URL", url)
    formatter = main.RedactingFormatter("%(message)s")
    try:
        raise ValueError(f"bad uri {url}")
    except ValueError:
        record = logging.LogRecord("dtaostats", logging.ERROR, "", 0, "node=%s", (url,), sys.exc_info())
    text = formatter.format(record)
    assert "KEY123" not in text and "node=wss://node.example.com" in text and "bad uri wss://node.example.com" in text
