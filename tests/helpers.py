"""Shared test helpers: synthetic snapshots and an offline RPC replay."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from dtaostats.chain import DEFAULT_OWNER_CUT, DEFAULT_VALIDATOR_SHARE, Snapshot, Subnet

FIXTURES = Path(__file__).parent / "fixtures"


def subnet(netuid: int, **overrides) -> Subnet:
    values = dict(
        netuid=netuid, name=f"sn{netuid}", registered_at=1_000_000, mechanism=1,
        first_emission_block=1_000_100, subtoken_enabled=True, registration_allowed=True,
        emission_enabled=True, tao_in=10_000.0, alpha_in=1_000_000.0, alpha_out=2_000_000.0,
        alpha_protocol=0.0, alpha_burned=100_000.0, pending=0.0, moving_price=0.01,
        ema_halving_blocks=201_600, miner_burned=0.0,
        weights=(0.0, 0.0, DEFAULT_OWNER_CUT, DEFAULT_VALIDATOR_SHARE,
                 1 - DEFAULT_OWNER_CUT - DEFAULT_VALIDATOR_SHARE),
        gamma=[], gamma_enabled=False, recycle_owner_incentive=False, tempo=360,
        last_epoch_block=0, quote_weight=0.5, tao_reservoir=0.0, alpha_reservoir=0.0,
        fee_rate=33 / 65535, root_prop=0.1, tao_in_emission=0.0, alpha_in_emission=0.0,
        alpha_out_emission=0.0, excess_tao=0.0, root_sell_tao=0.0,
    )
    values.update(overrides)
    return Subnet(**values)


def snapshot(*subnets: Subnet, **overrides) -> Snapshot:
    values = dict(
        block=9_000_000, block_hash="0x00", timestamp=1_796_000_000.0,
        total_issuance=11_000_000.0, root_stake=5_000_000.0, tao_weight=0.18,
        moving_alpha=0.0003, gate_bar=0.0, gate_rank=48, gate_quantile=0.75,
        gate_exponent=3.0, gamma_enabled=True, network_immunity_period=432_000,
        tao_in_refund_block=8_334_450, subnet_limit=160,
    )
    values.update(overrides)
    snap = Snapshot(**values)
    snap.subnets = {s.netuid: s for s in subnets}
    return snap


class ReplayRpc:
    """Serves JSON-RPC results recorded from a live node (see record_fixture.py)."""

    def __init__(self, path: Path):
        with gzip.open(path, "rt") as fh:
            self.recorded = json.load(fh)
        from dtaostats.rpc import RpcStats
        self.stats = RpcStats()
        self.url = "replay"

    def _lookup(self, method, params):
        key = json.dumps([method, params])
        if key not in self.recorded:
            raise KeyError(f"not recorded: {key[:200]}")
        return self.recorded[key]

    def call(self, method, params=None):
        self.stats.calls += 1
        return self._lookup(method, params or [])

    def batch(self, calls):
        return [self.call(m, p) for m, p in calls]

    # Same helpers as dtaostats.rpc.Rpc, built on call()/batch().
    from dtaostats.rpc import Rpc as _Rpc
    block_hash = _Rpc.block_hash
    finalized_head = _Rpc.finalized_head
    block_number = _Rpc.block_number
    query_storage_at = _Rpc.query_storage_at
    keys_paged = _Rpc.keys_paged
