import json
import math
import unittest
from functools import lru_cache

from dtaostats.chain.capture import captured_inputs
from dtaostats.chain.forecast import HORIZONS, _opening, run_scenario
from dtaostats.chain.sim import PENDINGS, advance_block
from dtaostats.chain.step import advance_step, epoch_schedule
from tests.test_closure import load_pair

FUNDING = dict(buy_resolves=True, injection_resolves=True, refund_succeeds=True)
BOOKKEEPING = ("BlocksSinceLastStep", "LastEpochBlock", "PendingEpochAt", "SubnetEpochIndex", "LastMechansimStepBlock")
# Rounding bound for gross drained alpha, k = 7200 against k = 1 over the same 7,200 blocks. Both drain everything
# accrued through the same last epoch block. The pending split floors each of its 4 PENDINGS buckets once per block
# (k = 1) or once per segment (k > 1): at most 1 rao per bucket per block apart, 4 rao per block per subnet.
DRAIN_RAO_PER_BLOCK = 4


@lru_cache(maxsize=None)
def _golden():
    p, _, addon, _ = load_pair("golden2")
    return captured_inputs(p, addon)["parent"], {int(n): v for n, v in addon["pot_free_rao"].items()}


def _start():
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
def _exact(blocks, marks):
    """The k = 1 transition of the none scenario (no sales): epoch heights, deferrals, gross drained alpha per
    subnet and the epoch bookkeeping fields at each mark."""
    state, funding = _start()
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
            books[offset] = {n: {k: r[k] for k in BOOKKEEPING} for n, r in state["subnets"].items()}
    return heights, deferrals, drained, books


def _stepped(k, blocks):
    """advance_step from the same opening, no sales: real epoch heights, epoch calls, gross drained, bookkeeping."""
    state, funding = _start()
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
    books = {n: {k: r[k] for k in BOOKKEEPING} for n, r in state["subnets"].items()}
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
            # k = 36 < every tempo but two: one call per real epoch, on that epoch's block (rule M otherwise).
            for n, hs in calls.items():
                self.assertTrue(set(hs) <= set(heights[n]))
        self.assertGreater(len(exact_heights), 100)

    def test_rule_m_k7200_drains_the_exact_alpha(self):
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
        heights, patches, deferrals = epoch_schedule(rows, t, 2, 2)
        self.assertEqual((heights[3], heights[4], heights[5]), ([t + 1], [t + 1], [t + 2]))
        self.assertGreaterEqual(deferrals, 1)
        self.assertEqual(patches[5]["PendingEpochAt"], 0)
        self.assertEqual(patches[5]["LastEpochBlock"], t + 2)
        heights, patches, _ = epoch_schedule(rows, t, 2, 0)
        self.assertEqual(heights[3], [])
        self.assertEqual(patches[3]["PendingEpochAt"], t + 3)
