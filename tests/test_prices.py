import json
import struct
import unittest
from pathlib import Path

from dtaostats.chain.amm import FAST_WEIGHT, PERQUINTILL, Pool, prices_and_anchors, spot
from dtaostats.chain.etao import accrue_split
from dtaostats.chain.fixed import Q32, Q64, U64_MAX, U128_MAX


def prices(pool=Pool(1, 1), after=None, **overrides):
    kwargs = dict(moving_price=0, fast_price=None, gamma_price=0, networks_added=True,
                  first_emission=None, moving_alpha=12_885, halving_blocks=201_600)
    return prices_and_anchors(9_399_999, overrides.pop("netuid", 1), overrides.pop("mechanism", 1),
                              pool, post_coinbase_pool=after, **(kwargs | overrides))


class PriceTests(unittest.TestCase):
    def test_two_quotients_and_api_saturation(self):
        """pallet/balancer.rs:220-228, runtime/src/lib.rs:2892-2895."""
        pool = Pool(5, 7, PERQUINTILL * 3 // 5)
        p = spot(1, pool)
        self.assertEqual(p, ((2 * Q64 // 3) * (5 * Q64 // 7)) >> 64)
        self.assertNotEqual(p, 10 * Q64 // 21)
        snap = prices(pool)["observed"]
        self.assertEqual((snap["price"], snap["trading_price"]), (5 * Q64 // 7, p))
        self.assertEqual(snap["spot_rao_per_alpha"], str((p * 10**9) >> 64))
        self.assertEqual(spot(1, Pool(U64_MAX, 1, PERQUINTILL // 100)), U128_MAX)
        self.assertEqual(prices(Pool(U64_MAX, 1))["observed"]["spot_rao_per_alpha"], str(U64_MAX))

    def test_unstarted_then_first_block(self):
        """tests/coinbase.rs:584-624. Age = 1 on FirstEmissionBlockNumber."""
        pool = Pool(1_000_000, 1_000_000)
        result = prices(pool, pool, moving_alpha=Q32 // 2, halving_blocks=10_000)
        self.assertEqual(result["observed"]["label"], "OBSERVED")
        child = result["next"]
        self.assertEqual((child["label"], child["block"]), ("PROJECTED", 9_400_000))
        self.assertEqual((child["moving_price"], child["fast_moving_price"], child["gamma_price"]),
                         (0, Q64, Q64))
        started = prices(pool, Pool(2, 1), first_emission=9_400_000, fast_price=Q64,
                         moving_alpha=Q32 // 2, halving_blocks=10_000)
        self.assertEqual(started["next"]["moving_price"], ((Q64 // 10_001) // 2) >> 32)
        self.assertEqual(started["next"]["fast_moving_price"], Q64 + FAST_WEIGHT)

    def test_phase_and_asymmetric_anchors(self):
        """stake_utils.rs:72-92,100-136; block_step.rs:21-31. Child spot is post-settlement."""
        self.assertNotIn("next", prices())
        result = prices(Pool(1, 2), Pool(6, 1), moving_price=Q32 // 2, first_emission=1,
                        fast_price=2 * Q64, gamma_price=Q64, halving_blocks=0)
        self.assertEqual(result["observed"]["trading_price"], Q64 // 2)
        child = result["next"]
        self.assertEqual(child["moving_price"], Q32 // 2 + 12_885 // 2)
        self.assertEqual(child["fast_moving_price"], 2 * Q64 + 4 * FAST_WEIGHT)
        self.assertEqual(child["gamma_price"], Q64 + FAST_WEIGHT)
        down = prices(after=Pool(1, 2), fast_price=2 * Q64, gamma_price=Q64)["next"]
        self.assertEqual(down["fast_moving_price"], 2 * Q64 - 3 * FAST_WEIGHT // 2)
        self.assertEqual(down["gamma_price"], Q64 // 2)

    def test_root_stable_inactive_and_empty_pool(self):
        """pallet/impls.rs:22-35; block_step.rs:55-68; stake_utils.rs:40-50."""
        self.assertEqual(spot(1, Pool(77, 0)), 0)
        self.assertIsNone(prices(Pool(77, 0))["observed"]["price"])
        root = prices(after=Pool(0, 0), netuid=0, mechanism=0)
        self.assertEqual(root["observed"]["effective_moving_price"], Q64)
        self.assertEqual(root["next"]["gamma_price"], 0)
        stable = prices(after=Pool(0, 0), mechanism=0)
        self.assertIsNone(stable["next"]["fast_moving_price"])
        self.assertEqual(stable["next"]["gamma_price"], Q64)
        inactive = prices(after=Pool(1, 1), networks_added=False, moving_price=-7)
        self.assertEqual(inactive["observed"]["effective_moving_price"], 0)
        self.assertEqual(inactive["next"]["moving_price"], -7)


FIXTURES = Path(__file__).resolve().with_name("fixtures")
HEIGHTS = (9_631_790, 9_631_806)


def runtime_result(block, method):
    """One recorded runtime call at `block`: match the RPC id and the finalized hash before decoding."""
    folder = FIXTURES / "recorded-reads" / str(block)
    stats = json.loads((folder / "run_stats.json").read_bytes())
    req = next(folder.glob("*runtime_apis-networksadded.req.json"))
    calls = json.loads(req.read_bytes())
    call, = [c for c in calls if c["params"][0] == method]
    if stats["block"] != block or call["params"][2] != stats["H"]:
        raise ValueError("fixture block/hash mismatch")
    responses = json.loads(req.with_suffix("").with_suffix(".resp.json").read_bytes())
    response, = [r for r in responses if r["id"] == call["id"]]
    return bytes.fromhex(response["result"][2:])


def read_price_vector(block):
    """The recorded current_alpha_price_all vector; runtime/src/lib.rs:2898-2907."""
    data = runtime_result(block, "SwapRuntimeApi_current_alpha_price_all")
    mode = data[0] & 3
    if mode == 3:
        raise ValueError("noncanonical count for a vector of distinct u16 netuids")
    width = 1 << mode
    count = int.from_bytes(data[:width], "little") >> 2
    if len(data) != width + 10 * count:
        raise ValueError("price vector length mismatch")
    result = dict(struct.iter_unpack("<HQ", data[width:]))
    if len(result) != count:
        raise ValueError("duplicate price netuid")
    return result


def storage_changes(block):
    """The recorded state_queryStorageAt changes at the same hash."""
    folder = FIXTURES / "recorded-reads" / str(block)
    receipt, = json.loads(next(folder.glob("*qsa-0.resp.json")).read_bytes())["result"]
    if receipt["block"] != json.loads((folder / "run_stats.json").read_bytes())["H"]:
        raise ValueError("storage hash mismatch")
    return dict(receipt["changes"])


def large_compact(value):
    """Mode 3 SCALE compact encoding for the three observed SN72 reserves, all above 2^30."""
    width = (value.bit_length() + 7) // 8
    return bytes([((width - 4) << 2) | 3]) + value.to_bytes(width, "little")


class RecordedPriceTests(unittest.TestCase):
    def test_price_vectors_at_both_hashes(self):
        """Both *runtime_apis-networksadded request/response pairs. 132 (u16,u64) each."""
        for height in HEIGHTS:
            with self.subTest(height=height):
                decoded = read_price_vector(height)
                self.assertEqual(set(decoded), set(range(132)))
                self.assertEqual([decoded[n] for n in (0, 1, 72, 131)],
                                 [1_000_000_000, 5_291_066, 1_567_435, 4_272_084])

    def test_selected_fixture_reserves_floor_to_api(self):
        """Manual LE u64 reads from the two *qsa-0.resp.json receipts."""
        apex_pools = (Pool(20_706_209_238_786, 3_913_428_722_178_870, 499_999_993_894_986_427),
                      Pool(20_706_216_695_099, 3_913_430_131_407_331, 499_999_993_894_894_102))
        for height, apex in zip(HEIGHTS, apex_pools, strict=True):
            oracle = read_price_vector(height)
            for n, pool in [(1, apex), (72, Pool(5_309_692_505_519, 3_387_502_764_433_722))]:
                with self.subTest(height=height, netuid=n):
                    observed = prices_and_anchors(height, n, 1, pool, moving_price=0, fast_price=None,
                                                  gamma_price=0, networks_added=True, first_emission=None,
                                                  moving_alpha=12_885, halving_blocks=201_600)["observed"]
                    self.assertEqual(int(observed["spot_rao_per_alpha"]), oracle[n])

    def test_sn72_raw_weights_at_both_hashes(self):
        """SubnetEmissionWeights[72] in both *qsa-0 receipts, Identity netuid 0x4800."""
        key = "0x658faa385070e074c85bf6b568cf0555dc1c92ffdd636ce0bb9f5680dfb61d564800"
        for height in HEIGHTS:
            data = bytes.fromhex(storage_changes(height)[key][2:])
            count, *parts = struct.unpack("<B5Q", data)
            self.assertEqual(count, 5 << 2)
            self.assertEqual(sum(parts), U64_MAX)
            self.assertEqual(parts, [0, 0, 3_689_348_814_741_910_323,
                                     8_669_785_247_202_752_716, 6_087_610_011_764_888_576])
            # Controlled root/issuance inputs exercise the carve-out; only the weights are recorded here.
            empty = dict.fromkeys(("SubnetAlphaOut", "TotalAlphaIssuance", "PendingOwnerCut",
                                   "SubnetOwnerCutAccrued", "PendingServerEmission", "PendingValidatorEmission",
                                   "PendingRootAlphaDivs", "PendingGammaEmission", "AlphaBurned", "AlphaRecycled"), 0)
            result = accrue_split(height, alpha_out_q32=10**9 * Q32, weights=tuple(parts),
                                  gamma_targets=(), root_allowed=True, root_tao=10**9,
                                  tao_weight_parts=U64_MAX, alpha_in=0, alpha_reservoir=0, state=empty)
            end = result["before_epoch_rao"]
            self.assertEqual((end["PendingOwnerCut"], end["PendingServerEmission"]), ("199999999", "330009999"))
            self.assertGreater(int(end["PendingRootAlphaDivs"]), 0)
            self.assertLessEqual(abs(int(end["PendingValidatorEmission"]) + int(end["PendingRootAlphaDivs"])
                                     - 469_989_999), 1)

    def test_sn72_observed_tao_in_emission_zero(self):
        """rpc_info/dynamic_info.rs:21-26,59-64. Locate the row by three independently read balances."""
        pallet = "0x658faa385070e074c85bf6b568cf0555"
        # Identity NetUid(72), field order SubnetAlphaIn, SubnetAlphaOut, SubnetTAO.
        prefixes = ("2ce12f7007574647d692ac7edf8b7a53", "7837978cc6746112a2c9e680a18cfcb9",
                    "7a57dce016211512d1700561066b85a3")
        for height in HEIGHTS:
            values = storage_changes(height)
            balances = [int.from_bytes(bytes.fromhex(values[pallet + key + "4800"][2:]), "little")
                        for key in prefixes]
            row = b"".join(large_compact(v) for v in balances)
            data = runtime_result(height, "SubnetInfoRuntimeApi_get_all_dynamic_info")
            self.assertEqual(data.count(row), 1)
            offset = data.index(row) + len(row)
            # SCALE compact(1e9), compact(0), compact(0): alpha_out, alpha_in, tao_in emission.
            self.assertEqual(data[offset:offset + 6], struct.pack("<IBB", (10**9 << 2) | 2, 0, 0))

    def test_all_subnet_reserves_floor_to_api(self):
        """Join the decoded pool rows to the recorded API by netuid. runtime/src/lib.rs:2892-2907."""
        pair = {}
        for path in FIXTURES.glob("p2-*decoded.json"):
            pair.update(json.loads(path.read_bytes())["blocks"])
        self.assertEqual(len(pair), 6)
        for height in (*HEIGHTS, *map(int, pair)):
            inputs = json.loads((FIXTURES / f"p2-price-inputs-{height}.json").read_bytes())
            if height in HEIGHTS:
                block_hash = json.loads((FIXTURES / "recorded-reads" / str(height) / "run_stats.json").read_bytes())["H"]
                oracle = read_price_vector(height)
            else:
                block = pair[str(height)]
                block_hash = block["hash"]
                oracle = {row["netuid"]: row["price"] for row in block["current_alpha_price_all"]}
            self.assertEqual(inputs["hash"], block_hash)
            self.assertEqual({int(n) for n in inputs["subnets"]}, set(oracle))
            for n, (mechanism, tao, alpha, quote_parts) in inputs["subnets"].items():
                p = spot(mechanism, Pool(tao, alpha, quote_parts))
                self.assertEqual(min(U64_MAX, p * 10**9 >> 64), oracle[int(n)], (height, n))
