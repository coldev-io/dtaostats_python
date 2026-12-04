import json
import math
import unittest
from functools import lru_cache

from dtaostats import reads
from dtaostats.chain.capture import captured_inputs
from dtaostats.chain.forecast import HORIZONS, _opening, forecast, run_scenario
from dtaostats.chain.sim import PENDINGS, advance_block
from dtaostats.chain.step import advance_step, epoch_schedule
from dtaostats.forecast import adapter
from dtaostats.rpc import Client
from tests.fakes import GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode
from tests.test_closure import load_pair

FUNDING = dict(buy_resolves=True, injection_resolves=True, refund_succeeds=True)
BOOKKEEPING = ("BlocksSinceLastStep", "LastEpochBlock", "PendingEpochAt", "SubnetEpochIndex", "LastMechansimStepBlock",
               "LastYumaStepBlock")
# Rounding bound for gross drained alpha, k = 7200 against k = 1 over the same 7,200 blocks. Both drain everything
# accrued through the same last epoch block. The pending split floors each of its 4 PENDINGS buckets once per block
# (k = 1) or once per segment (k > 1): at most 1 rao per bucket per block apart, 4 rao per block per subnet.
DRAIN_RAO_PER_BLOCK = 4


@lru_cache(maxsize=None)
def _golden():
    p, _, addon, _ = load_pair("golden2")
    return captured_inputs(p, addon)["parent"], {int(n): v for n, v in addon["pot_free_rao"].items()}


@lru_cache(maxsize=None)
def _loop_parent():
    """The loop's parent: adapter.parent() of the run's snapshot from the recorded golden-2 answers (tests/fakes.FakeNode,
    which tests/golden_node.py serves). It carries each subnet's SubnetEpochConsensus as read."""
    node, clock = FakeNode(), FakeClock()
    client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
    return adapter.parent(reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID)))


def _start(real=False):
    """The opening state: the fixture with the add-on's pots, or (real) the loop's parent as forecast() opens it."""
    if real:
        state = _opening(_loop_parent(), None, {})
    else:
        parent, free = _golden()
        state = _opening(parent, free)
    return state, dict.fromkeys(state["subnets"], FUNDING)


def _oracle(state, height):
    """run_scenario's per-block oracle refresh (forecast.py)."""
    oracle = state["globals"]["TaoUsdPrice"]
    if oracle is not None:
        age = max(0, height - oracle["fed_at"])
        rate = (oracle["accepted"] * 66_000 + 10**9 - 1) // 10**9
        accepted = min(oracle["feed"], (1 << 64) - 1, oracle["accepted"] + age * rate)
        state["globals"]["TaoUsdPrice"] = oracle | dict(accepted=accepted, fed_at=height)


@lru_cache(maxsize=None)
def _exact(blocks, marks, real=False):
    """The k = 1 transition of the none scenario (no sales): epoch heights, deferrals, gross drained alpha per
    subnet and the epoch bookkeeping fields at each mark."""
    state, funding = _start(real)
    heights, drained, deferrals, books = {}, {}, {}, {}
    for offset in range(1, blocks + 1):
        step = advance_block(state, funding=funding, refund_dust_rao=0, flush_recycled={}, no_late_writes=True,
                             light=True, compact=True)
        for n, status in step["statuses"].items():
            if status == "drained":
                heights.setdefault(n, []).append(step["block"])
            elif status == "deferred":
                deferrals[offset] = deferrals.get(offset, 0) + 1
        for n in step["payouts"]:
            drained[n] = drained.get(n, 0) + sum(step["pre"][n][k] for k in PENDINGS)
        state = step["next_state"]
        _oracle(state, step["block"])
        if offset in marks:
            books[offset] = {n: {k: r.get(k) for k in BOOKKEEPING} for n, r in state["subnets"].items()}
    return heights, deferrals, drained, books


def _stepped(k, blocks, real=False):
    """advance_step from the same opening, no sales: real epoch heights, epoch calls, gross drained, bookkeeping."""
    state, funding = _start(real)
    heights, calls, drained, credits = {}, {}, {}, []

    def drain(height, n, gross, legs, live):
        calls.setdefault(n, []).append(height)
        drained[n] = drained.get(n, 0) + gross

    done = 0
    while done < blocks:
        n_blocks = min(k, blocks - done)
        step = advance_step(state, n_blocks, funding=funding, on_epoch=drain)
        for n, hs in step["epochs"].items():
            heights.setdefault(n, []).extend(hs)
        credits.append((step["credit"], sum(step["spent"].values()), step["recycled"], step["deferrals"]))
        state = step["next_state"]
        done += n_blocks
    books = {n: {k: r.get(k) for k in BOOKKEEPING} for n, r in state["subnets"].items()}
    return heights, calls, drained, books, credits


class ForecastStepTests(unittest.TestCase):
    def test_k1_is_the_exact_engine_byte_identical(self):
        """step_k=1 runs the per-block engine itself: identical bytes to the call without step_k."""
        parent, free = _golden()
        plain = run_scenario(parent, "root", (720,), pot_free=free)
        k1 = run_scenario(parent, "root", (720,), pot_free=free, step_k=1)
        self.assertEqual(json.dumps(plain, sort_keys=True, allow_nan=False).encode(),
                         json.dumps(k1, sort_keys=True, allow_nan=False).encode())
        self.assertNotIn("step_k", plain["audit"])
        for bad in (0, -1, 2.0, True):
            with self.assertRaises(ValueError):
                run_scenario(parent, "root", (720,), pot_free=free, step_k=bad)

    def test_k36_epoch_heights_and_bookkeeping_match_exact(self):
        """Every subnet runs the same epochs at the same real heights as k = 1 (sim._due, MaxEpochsPerBlock
        deferral included), over 720 and 7,200 blocks; the bookkeeping fields match at the end."""
        exact_heights, exact_deferrals, _, exact_books = _exact(7200, (720, 7200))
        opening = _start()[0]["number"]
        for blocks in (720, 7200):
            heights, calls, _, books, credits = _stepped(36, blocks)
            want = {n: [h for h in hs if h <= opening + blocks] for n, hs in exact_heights.items()}
            want = {n: hs for n, hs in want.items() if hs}
            self.assertEqual({n: hs for n, hs in heights.items() if hs}, want)
            self.assertEqual(sum(c[3] for c in credits), sum(v for o, v in exact_deferrals.items() if o <= blocks))
            self.assertEqual(books, exact_books[blocks])
            # k = 36 < every tempo but two: one call per real epoch, on that epoch's block; a step holding more than
            # one real epoch of a subnet calls it once, at the last of them.
            for n, hs in calls.items():
                self.assertTrue(set(hs) <= set(heights[n]))
        self.assertGreater(len(exact_heights), 100)

    def test_k7200_drains_the_exact_alpha(self):
        """k = 7200 over 7,200 blocks: one epoch call per subnet at its last real epoch block, with every real
        epoch counted in the bookkeeping, drains the same gross alpha per subnet as k = 1, within
        DRAIN_RAO_PER_BLOCK rao per block."""
        exact_heights, _, exact_drained, exact_books = _exact(7200, (720, 7200))
        heights, calls, drained, books, _ = _stepped(7200, 7200)
        self.assertEqual({n: hs for n, hs in heights.items() if hs}, exact_heights)
        self.assertEqual(calls, {n: [hs[-1]] for n, hs in exact_heights.items()})
        self.assertEqual(books, exact_books[7200])
        self.assertEqual(set(drained), set(exact_drained))
        for n, amount in exact_drained.items():
            self.assertLessEqual(abs(drained[n] - amount), DRAIN_RAO_PER_BLOCK * 7200, f"SN{n}")
        self.assertGreater(sum(exact_drained.values()), 0)

    def test_tao_credit_balance_per_step(self):
        """Each step spends or recycles exactly its k blocks of credit; alpha conservation holds in run_scenario."""
        _, _, _, _, credits = _stepped(36, 720)
        self.assertEqual(len(credits), 20)
        for credit, spent, recycled, _ in credits:
            self.assertEqual(spent + recycled, credit)
            self.assertGreater(spent, 0)
        parent, free = _golden()
        result = run_scenario(parent, "root_miner", (720,), pot_free=free, step_k=36)
        audit = result["audit"]
        self.assertEqual(audit["minted"], audit["credited"] + audit["burned"] + audit["recycled"])
        self.assertEqual((audit["steps"], audit["subnet_blocks"], audit["unassigned_epoch_rao"]), (20, 720 * 131, 0))

    def test_cells_finite_at_full_horizons(self):
        """k = 7200 and k = 1800 at the default horizons: every cell a finite float, the 4-week yield present."""
        parent, free = _golden()
        for scenario, k in (("root", 7200), ("root_miner", 7200), ("root_miner", 1800)):
            result = run_scenario(parent, scenario, HORIZONS, pot_free=free, step_k=k)
            self.assertEqual(result["audit"]["blocks"], HORIZONS[-1])
            self.assertEqual(result["audit"]["steps"], HORIZONS[-1] // k)
            name = "net_yield_pct" if scenario == "root" else "est_yield_pct"
            for n, cells in result["horizons"].items():
                self.assertEqual(set(cells), {str(h) for h in HORIZONS})
                self.assertIn(name, cells[str(HORIZONS[-1])])
                for values in cells.values():
                    for value in values.values():
                        self.assertIs(type(value), float)
                        self.assertTrue(math.isfinite(value), f"SN{n}")

    def test_schedule_counts_deferral(self):
        """MaxEpochsPerBlock admits due subnets in NetworksAdded order and defers the rest one block."""
        state, _ = _start()
        rows = {n: r.copy() for n, r in state["subnets"].items()}
        t = state["number"]
        for n in (3, 4, 5):
            rows[n].update(Tempo=360, BlocksSinceLastStep=359, LastEpochBlock=t - 359, PendingEpochAt=0)
        heights, patches, deferrals, _ = epoch_schedule(rows, t, 2, 2)
        self.assertEqual((heights[3], heights[4], heights[5]), ([t + 1], [t + 1], [t + 2]))
        self.assertGreaterEqual(deferrals, 1)
        self.assertEqual(patches[5]["PendingEpochAt"], 0)
        self.assertEqual(patches[5]["LastEpochBlock"], t + 2)
        heights, patches, _, _ = epoch_schedule(rows, t, 2, 0)
        self.assertEqual(heights[3], [])
        self.assertEqual(patches[3]["PendingEpochAt"], t + 3)

    def test_null_priority_takes_the_block_alone(self):
        """sim.py:78-92: a due Null subnet runs first and caps its height at one epoch; sim.py:149-153: it keeps
        LastYumaStepBlock."""
        state, _ = _start()
        rows = {n: r.copy() for n, r in state["subnets"].items()}
        t = state["number"]
        for n in (3, 4, 5):
            rows[n].update(Tempo=360, BlocksSinceLastStep=359, LastEpochBlock=t - 359, PendingEpochAt=0)
        rows[5]["SubnetEpochConsensus"] = "Null"
        heights, patches, deferrals, unresolved = epoch_schedule(rows, t, 2, 2)
        self.assertEqual((heights[3], heights[4], heights[5]), ([t + 2], [t + 2], [t + 1]))
        self.assertGreaterEqual(deferrals, 2)
        self.assertEqual(unresolved, set())
        self.assertNotIn("LastYumaStepBlock", patches[5])
        self.assertEqual(patches[3]["LastYumaStepBlock"], t + 2)

    def test_real_parent_epoch_heights_and_bookkeeping_match_exact(self):
        """The loop's parent (adapter.parent, recorded golden-2 answers) carries SubnetEpochConsensus; the Null list
        is read from the key. k = 36 gives the k = 1 epoch heights, deferrals and bookkeeping over 720 and 7,200."""
        state, _ = _start(real=True)
        modes = {n: r["SubnetEpochConsensus"] for n, r in state["subnets"].items()}
        nulls = sorted(n for n, mode in modes.items() if mode == "Null")
        self.assertEqual(len(modes), len(_loop_parent()["subnets"]))
        self.assertTrue(nulls and set(modes.values()) == {"Yuma", "Null"})
        exact_heights, exact_deferrals, _, exact_books = _exact(7200, (720, 7200), real=True)
        self.assertTrue(all(exact_heights.get(n) for n in nulls if state["subnets"][n]["Tempo"] <= 7200))
        for blocks in (720, 7200):
            heights, _, _, books, credits = _stepped(36, blocks, real=True)
            want = {n: [h for h in hs if h <= state["number"] + blocks] for n, hs in exact_heights.items()}
            self.assertEqual({n: hs for n, hs in heights.items() if hs}, {n: hs for n, hs in want.items() if hs})
            self.assertEqual(sum(c[3] for c in credits), sum(v for o, v in exact_deferrals.items() if o <= blocks))
            self.assertEqual(books, exact_books[blocks])

    def test_loop_path_runs_stepped_on_the_real_parent(self):
        """forecast.forecast(parent, scenario, horizons, step_k=360) on the loop's parent: every listed subnet's
        cells finite, the Null subnets included."""
        for scenario in ("root", "root_miner"):
            result = forecast(_loop_parent(), scenario, (360, 720), step_k=360)
            self.assertEqual(len(result["rows"]), 128)
            for n, row in result["rows"].items():
                for values in row["sim"][scenario].values():
                    self.assertTrue(all(type(v) is float and math.isfinite(v) for v in values.values()), f"SN{n}")

    def test_any_non_yuma_consensus_runs_and_is_labelled(self):
        """A consensus value other than Yuma or Null never raises in step mode: those subnets (and any subnet due
        beside one at its slot) are undefined, never computed as Yuma."""
        parent = _loop_parent()
        odd = {"1": "Swarm", "2": None, "3": 7}
        parent = parent | {"subnets": {n: r | {"SubtensorModule.SubnetEpochConsensus": odd[n]} if n in odd else r
                                       for n, r in parent["subnets"].items()}}
        result = forecast(parent, "root_miner", (720,), step_k=36)
        for n in odd:
            cells = result["rows"][int(n)]["sim"]["root_miner"]["720"]
            self.assertTrue(cells and all(v is None for v in cells.values()), n)
            self.assertTrue(any("SubnetEpochConsensus" in why for why in result["labels"][int(n)]["undefined"]), n)
        defined = [n for n, row in result["rows"].items()
                   if row["sim"]["root_miner"]["720"]["price_drop_pct"] is not None]
        self.assertGreater(len(defined), 100)
