"""The faster simulation gives exactly what the first, plain version gave."""

import dataclasses
import json
from pathlib import Path

import pytest

from dtaostats.emission import (
    DEFAULT_VALIDATOR_SHARE,
    emission_for_issuance,
    root_sells,
    subnet_emissions,
)
from dtaostats.metrics import listed
from dtaostats.model import decode
from dtaostats.simulate import BLOCKS_PER_DAY, DEFAULT_HORIZON_DAYS, _run, gamma_tao

FIX = Path(__file__).parent / "fixtures"


def plain_run(snap, s, tao_emission, root_sells, miners_sell, step, gamma_buy_tao=0.0):
    """The simulation loop as first written (commit 7d21fdb), kept as the reference."""
    tao, alpha = s.tao, s.alpha_in
    if not alpha or not tao:
        return (0.0, 0.0, 0.0)
    start = tao / alpha
    issuance = s.alpha_issuance
    weighted_root = snap.root_tao * snap.tao_weight
    price_factor = s.pool_price / start
    validator_slot, miner_slot = s.weights[3], s.weights[4]
    miner_keep = miner_slot * (1 - min(s.miner_burned, 1.0))
    out = []
    block, checkpoints = 0, [d * BLOCKS_PER_DAY for d in DEFAULT_HORIZON_DAYS]
    while checkpoints:
        alpha_out = emission_for_issuance(issuance)
        rp = weighted_root / (weighted_root + issuance)
        price = price_factor * tao / alpha
        alpha_in = min(tao_emission / price, rp * alpha_out)
        excess = tao_emission - alpha_in * price
        ratio = tao / alpha
        alpha += alpha_in * step
        tao = alpha * ratio
        if excess > 0 or gamma_buy_tao > 0:
            k = tao * alpha
            tao += (max(excess, 0.0) + gamma_buy_tao) * step
            alpha = k / tao
        sold = alpha_out * s.gamma_share
        if root_sells:
            sold += alpha_out * min(DEFAULT_VALIDATOR_SHARE * rp, validator_slot)
        if miners_sell:
            sold += alpha_out * miner_keep
        if sold:
            k = tao * alpha
            alpha += sold * step
            tao = k / alpha
        issuance += (alpha_in + alpha_out) * step
        block += step
        if block >= checkpoints[0]:
            checkpoints.pop(0)
            out.append(100 * (1 - (tao / alpha) / start))
    return tuple(out)


def assert_same(snap, s, e, sells, step, g):
    fast = _run(snap, s, e, sells, step, g)
    assert fast.root == plain_run(snap, s, e, sells, False, step, g), s.netuid
    assert fast.root_and_miners == plain_run(snap, s, e, sells, True, step, g), s.netuid


@pytest.mark.parametrize(("block", "step", "every"), [(9_632_198, 20, 1), (9_632_199, 7, 8)])
def test_same_drops_as_the_plain_loop(block, step, every):
    """Every listed subnet at the default step; a sample at a step that does not divide a day."""
    snap = decode(json.loads((FIX / f"snapshot_{block}.json").read_text()))
    emissions, buys, sells = subnet_emissions(snap), gamma_tao(snap), root_sells(snap)
    for n in listed(snap)[::every]:
        assert_same(snap, snap.subnets[n], emissions.get(n, 0.0), sells, step, buys.get(n, 0.0))


def test_same_drops_across_a_halving():
    """No fixture subnet is near 10.5 M α, so move one there: its α emission halves mid-run."""
    snap = decode(json.loads((FIX / "snapshot_9632198.json").read_text()))
    s = snap.subnets[86]
    s = dataclasses.replace(s, alpha_out=10_500_000 - 50_000 - s.alpha_in - s.alpha_reservoir)
    assert emission_for_issuance(s.alpha_issuance) == 1.0
    for sells in (True, False):  # at least 1 α a block for 201,600 blocks crosses the 50,000 gap
        assert_same(snap, s, 0.002, sells, 20, 0.0005)
