"""The run contract: the default node is the local one and nothing else is contacted; every
written document is complete and from one block; the per-block cycle takes seconds."""
import asyncio
import csv
import dataclasses
import io
import json
import math
import os
import re
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from dtaostats import cli, metrics, model, output, simulate
from dtaostats import storage as st

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..")
FIXTURE = os.path.join(HERE, "fixtures", "snapshot_9630140.json.gz")


def _args(*extra):
    with mock.patch.dict(os.environ, {}, clear=True):
        return cli.parse_args(list(extra))


class DefaultNodeTest(unittest.TestCase):
    def test_cli_default_is_the_local_node_and_no_fallback(self):
        args = _args()
        self.assertEqual(args.url, "ws://127.0.0.1:9944")
        self.assertIsNone(args.archive_url)
        with mock.patch.dict(os.environ, {"DTAOSTATS_URL": "ws://node.example:9944"}, clear=True):
            self.assertEqual(cli.parse_args([]).url, "ws://node.example:9944")
        with mock.patch.dict(os.environ, {"DTAOSTATS_URL": ""}, clear=True):
            self.assertEqual(cli.parse_args([]).url, "ws://127.0.0.1:9944")

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "docker-compose.yml")),
                         "not in the image")
    def test_compose_points_at_the_host_node(self):
        with open(os.path.join(ROOT, "docker-compose.yml")) as f:
            compose = f.read()
        self.assertIn("DTAOSTATS_URL: ${DTAOSTATS_URL:-ws://127.0.0.1:9944}", compose)
        backend = compose.split("  backend:")[1].split("\n  web:")[0]
        self.assertRegex(backend, r"\n    network_mode: host\s")

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "docker-compose.yml")),
                         "not in the image")
    def test_compose_choices_match_the_cli_defaults(self):
        """docker compose up runs with the same modelling choices as a bare `python3 -m dtaostats`."""
        with open(os.path.join(ROOT, "docker-compose.yml")) as f:
            compose = dict(re.findall(r"DTAOSTATS_(\w+): \$\{DTAOSTATS_\w+:-([^}]*)\}", f.read()))
        for name, value in dataclasses.asdict(_args().choices).items():
            self.assertIn(name.upper(), compose, name)
            want = value if isinstance(value, str) else float(value)
            got = compose[name.upper()] if isinstance(value, str) else float(compose[name.upper()])
            self.assertEqual(got, want, name)

    def test_no_public_endpoint_in_the_runtime(self):
        """Only the node is ever contacted: no URL of a remote host in code, image or compose."""
        files = [p for p in (os.path.join(ROOT, "Dockerfile"),
                             os.path.join(ROOT, "docker-compose.yml")) if os.path.exists(p)]
        pkg = os.path.join(ROOT, "dtaostats")
        files += [os.path.join(pkg, f) for f in os.listdir(pkg) if f.endswith(".py")]
        for path in files:
            with open(path) as f:
                text = f.read()
            for url in re.findall(r"\b(?:wss?|https?)://[^\s\"'`)]+", text):
                self.assertRegex(url, r"^(?:wss?|https?)://(127\.0\.0\.1|localhost|host\.docker"
                                      r"\.internal)[:/]", f"{path}: {url}")


class CompleteOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta, raw = st.load_snapshot(FIXTURE)
        cls.raw = raw
        cls.args = _args("--from-snapshot", FIXTURE)
        t = time.perf_counter()
        cls.js, cls.cs, cls.timings = asyncio.run(cli.generate(
            st.SnapshotSource(raw), cls.meta["block"], cls.meta["hash"], cls.meta["spec"],
            cls.args, forecaster=cli.Forecaster(cls.args)))
        cls.elapsed = time.perf_counter() - t

    def test_every_forecast_key_is_present_and_finite(self):
        doc = json.loads(self.js)
        keys = metrics.forecast_keys(self.args.horizon_list)
        self.assertIn("yield_4wpct", keys)
        subnets = {k: v for k, v in doc.items() if k.startswith("sn")}
        self.assertEqual(len(subnets), doc["meta"]["subnets"])
        for name, m in subnets.items():
            for k in keys:
                self.assertIsInstance(m.get(k), float, f"{name} {k}")
                self.assertTrue(math.isfinite(m[k]), f"{name} {k}")
        self.assertIsInstance(doc["locked_increase_per_block"], float)

    def test_one_block_per_document(self):
        doc = json.loads(self.js)
        self.assertEqual(doc["meta"]["forecast_block"], doc["block"])
        rows = list(csv.DictReader(io.StringIO(self.cs)))
        self.assertEqual({r["block"] for r in rows}, {str(doc["block"])})
        for r in rows:
            for k in metrics.forecast_keys(self.args.horizon_list):
                col = k + "%" if f"{k}%" in r else k
                self.assertNotEqual(r[col], "", f"sn{r['sn']} {col}")

    def test_incomplete_documents_are_refused(self):
        sn = model.build(asyncio.run(st.fetch_state(
            st.SnapshotSource(self.raw), self.meta["block"], self.meta["hash"], self.meta["spec"])))
        hs = metrics.parse_horizons("1d")
        out, _, _ = metrics.compute(sn, step=360, horizons=hs)
        output.check_complete(out, hs)
        first = next(iter(out))
        broken = {n: dict(m) for n, m in out.items()}
        broken[first]["price_drop_one_day"] = None
        with self.assertRaises(output.IncompleteOutput):
            output.check_complete(broken, hs)
        del broken[first]["price_drop_one_day"]
        with self.assertRaises(output.IncompleteOutput):
            output.check_complete(broken, hs)
        with self.assertRaises(output.IncompleteOutput):      # another horizon's keys
            output.check_complete(out, metrics.parse_horizons("1d,3d"))

    def test_pool_without_price_has_a_zero_drop(self):
        sn = model.build(asyncio.run(st.fetch_state(
            st.SnapshotSource(self.raw), self.meta["block"], self.meta["hash"], self.meta["spec"])))
        x = sn.x.copy()
        x[0] = 0.0
        hs = metrics.parse_horizons("1d")
        with np.errstate(all="ignore"):     # the empty pool's own swap math is 0/0
            fc = metrics.forecast(dataclasses.replace(sn, x=x), step=360, horizons=hs)
        self.assertEqual(fc.per_subnet[int(sn.netuid[0])]["price_drop_one_day"], 0.0)

    def test_pair_written_together(self):
        with tempfile.TemporaryDirectory() as d:
            args = _args("--out-dir", d)
            cli.write_outputs(args, 5, '{"block":5}', "sn,block\n1,5\n")
            self.assertEqual(sorted(os.listdir(d)), ["dtaostats.csv", "dtaostats.json"])
            with open(os.path.join(d, "dtaostats.csv")) as f:
                self.assertEqual(f.read(), "sn,block\n1,5\n")

    def test_cycle_takes_seconds(self):
        """Smoke test: read (from the snapshot), metrics and the 3-scenario forecast to
        28 days for 128 subnets. ~2 s on a laptop core; the bound leaves room for slow CI."""
        self.assertLess(self.elapsed, 20.0)
        n_steps = sum(1 for _ in simulate._steps(simulate.step_schedule(
            [h.blocks for h in self.args.horizon_list], self.args.step, self.args.max_step)))
        self.assertEqual(n_steps, 720 * 3)
        doc = json.loads(self.js)
        self.assertEqual(doc["meta"]["simulation_steps"],
                         [{"to_block": 7200, "step": 10}, {"to_block": 50400, "step": 60},
                          {"to_block": 201600, "step": 210}])


class ForecasterTest(unittest.TestCase):
    def test_each_block_gets_its_own_forecast(self):
        meta, raw = st.load_snapshot(FIXTURE)
        sn = model.build(asyncio.run(st.fetch_state(st.SnapshotSource(raw), meta["block"],
                                                    meta["hash"], meta["spec"])))
        args = _args("--horizons", "1d", "--step", "360")
        fc = cli.Forecaster(args)
        a = asyncio.run(fc.get(sn))
        b = asyncio.run(fc.get(dataclasses.replace(sn, block=sn.block + 1)))
        self.assertEqual((a.block, b.block), (sn.block, sn.block + 1))
        args = _args("--horizons", "1d", "--step", "360", "--forecast-every", "3")
        fc = cli.Forecaster(args)
        blocks = [asyncio.run(fc.get(dataclasses.replace(sn, block=sn.block + i))).block
                  for i in range(4)]
        self.assertEqual(blocks, [sn.block] * 3 + [sn.block + 3])


class StepScheduleTest(unittest.TestCase):
    def test_schedule(self):
        self.assertEqual(simulate.step_schedule([7200, 50400, 201600], 10, 360),
                         [(7200, 10), (50400, 60), (201600, 210)])
        self.assertEqual(simulate.step_schedule([7200, 50400, 201600], 20, 360),
                         [(7200, 20), (50400, 120), (201600, 360)])
        self.assertEqual(simulate.step_schedule([7200, 201600], 20, 0),
                         [(7200, 20), (201600, 20)])
        # steps end on every horizon
        steps = list(simulate._steps([(7, 3), (20, 5)]))
        self.assertEqual([k for k, _ in steps], [3, 3, 1, 5, 5, 3])
        self.assertEqual([m for _, m in steps if m], [7, 20])


if __name__ == "__main__":
    unittest.main()
