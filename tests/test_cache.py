"""Daemon refreshes: the StateCache re-reads only per-block storage, with the same result.
Also the one-time, clear failure on an unwritable output directory."""
import asyncio
import os
import tempfile
import unittest

from dtaostats import cli
from dtaostats import storage as st

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "snapshot_9630140.json.gz")


class CountingSource(st.SnapshotSource):
    def __init__(self, raw):
        super().__init__(raw)
        self.queried = 0
        self.listed = 0

    async def query(self, keys):
        self.queried += len(keys)
        return await super().query(keys)

    async def keys(self, prefix):
        found = await super().keys(prefix)
        self.listed += len(found)
        return found


class CacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta, cls.raw = st.load_snapshot(FIXTURE)

    def fetch(self, cache, block_offset=0):
        src = CountingSource(self.raw)
        m = self.meta
        state = asyncio.run(st.fetch_state(src, m["block"] + block_offset, m["hash"], m["spec"],
                                           cache))
        return state, src

    def test_second_refresh_reads_less_and_agrees(self):
        cold, src_cold = self.fetch(None)
        cache = st.StateCache()
        self.fetch(cache)
        warm, src_warm = self.fetch(cache, block_offset=5)
        self.assertLess(src_warm.queried, src_cold.queried / 3)
        self.assertLess(src_warm.listed, src_cold.listed / 2)
        for name in ("subnets", "dividend_stake", "nominator_divs", "root_divs", "root_gross",
                     "basket_queue", "basket_holdings", "miner_own", "earners"):
            self.assertEqual(getattr(warm, name), getattr(cold, name), name)

    def test_subnet_set_or_runtime_change_drops_the_cache(self):
        cache = st.StateCache()
        cold, _ = self.fetch(cache)
        real = cache.signature
        cache.signature = (real[0] - 1, real[1])        # as if a subnet had been added
        with self.assertLogs("dtaostats.storage", "INFO") as logs:
            again, src = self.fetch(cache, block_offset=1)
        self.assertIn("reading everything again", logs.output[0])
        self.assertEqual(cache.signature, real)
        self.assertEqual(again.subnets, cold.subnets)
        self.assertGreater(src.listed, 1000)             # listed afresh

    def test_cache_expires(self):
        cache = st.StateCache(ttl=10)
        self.fetch(cache)
        _, src = self.fetch(cache, block_offset=10)
        self.assertIsNone(cache.get("never-stored", 0))
        self.assertGreater(src.queried, 0)
        self.assertEqual(cache.slow["baskets"][0], self.meta["block"] + 10)


class OutDirTest(unittest.TestCase):
    def test_unwritable_out_dir_fails_once_with_a_message(self):
        with tempfile.NamedTemporaryFile() as f:      # a file where a directory should be
            with self.assertRaises(SystemExit) as ctx:
                cli.check_out_dir(os.path.join(f.name, "out"))
        self.assertIn("cannot write to the output directory", str(ctx.exception.code))
        self.assertIn("DTAOSTATS_UID", str(ctx.exception.code))

    def test_daemon_reports_once_and_waits(self):
        async def scenario(path):
            stop = asyncio.Event()
            asyncio.get_running_loop().call_later(0.2, stop.set)
            with self.assertLogs("dtaostats", level="ERROR") as logs:
                await cli.wait_for_out_dir(path, stop)
            return logs.output

        with tempfile.NamedTemporaryFile() as f:
            output = asyncio.run(scenario(os.path.join(f.name, "out")))
        self.assertEqual(len(output), 1)
        self.assertIn("Waiting until it is writable", output[0])


if __name__ == "__main__":
    unittest.main()
