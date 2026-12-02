"""The service loop survives a failed connection and skips blocks it has already written."""

import asyncio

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

    async def fake_run_once(reader, block, save, block_hash=None):
        runs.append(block)
        return block

    monkeypatch.setattr(main, "ChainReader", FakeReader)
    monkeypatch.setattr(main, "run_once", fake_run_once)
    monkeypatch.setattr(main, "INTERVAL", 0)
    with caplog.at_level("INFO", logger="dtaostats"):
        asyncio.run(main.loop(iterations=4))
    assert FakeReader.instances == 2
    assert runs == [100, 101]
    assert "run failed: ConnectionError: socket dropped" in caplog.text
