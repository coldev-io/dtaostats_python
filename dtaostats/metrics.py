"""Per-subnet figures: what the chain state says now, and what a projection adds.

Amounts are in TAO or alpha (not rao), prices in TAO per alpha, shares are
fractions, and names ending in `pct` are percentages.
"""

from __future__ import annotations

import numpy as np

from .simulate import TWO32, Frame, fixed_fraction, next_epoch_block
from .snapshot import Snapshot
from .storage import PERQUINTILL

RAO = 1e9


def current(snap: Snapshot, shares: dict[int, tuple[float, float]]) -> dict[int, dict]:
    """Figures that follow from the chain state at the snapshot's block, per netuid.

    `shares` gives each subnet's share of the next block's TAO emission
    before and after the emission gate.
    """
    block = snap.block
    refund_block = snap.values["TaoInRefundDeploymentBlock"]
    immunity = snap.values["NetworkImmunityPeriod"]
    figures = {}
    for i, netuid in enumerate(snap.netuids):
        row = {name: column[i] for name, column in snap.subnets.items()}
        tao_in = row["SubnetTAO"] / RAO
        alpha_in = row["SubnetAlphaIn"] / RAO
        alpha_out = row["SubnetAlphaOut"] / RAO
        protocol = row["SubnetProtocolAlpha"] / RAO
        staked = row["TotalAlphaStaked"] / RAO
        held = staked + protocol
        quote_weight = row["SwapBalancer"] / PERQUINTILL
        price = _ratio(tao_in, alpha_in)
        # If every staker sold, this much TAO would be left in the pool.
        tao_locked = tao_in * _ratio(alpha_in, alpha_in + staked)
        registered_at = row["NetworkRegisteredAt"]
        # Subnets registered after this block share their TAO with the pool's alpha when dissolved.
        pool_shares_refund = registered_at > refund_block
        burn, recycle, owner, validator, miner = (fixed_fraction(w) for w in row["SubnetEmissionWeights"])
        miner_burned = min(row["MinerBurned"] / TWO32, 1.0)
        started = row["FirstEmissionBlockNumber"] is not None
        share, gated = shares.get(netuid, (0.0, 0.0))
        next_epoch = next_epoch_block(
            block, row["Tempo"], row["LastEpochBlock"], row["BlocksSinceLastStep"], row["PendingEpochAt"]
        )
        figures[netuid] = {
            # The fifteen fields of the previous dtaostats.json, with their meaning unchanged.
            "price": price,
            "trading_price": (1.0 - quote_weight) / quote_weight * price,
            "low_price": _ratio(tao_locked, alpha_in + staked),
            "tao_in": tao_in,
            "alpha_in": alpha_in,
            "alpha_out": alpha_out,
            "alpha_held": held,
            "alpha_burned": alpha_out - held,
            "alpha_ratio": _ratio(alpha_in, held),
            "tao_locked": tao_locked,
            "tao_dereg_excess": _dereg_excess(tao_in, alpha_in, held, quote_weight),
            "liq_price": _ratio(tao_in, held + alpha_in if pool_shares_refund else held),
            "root_prop": row["RootProp"] / TWO32,
            "yield_4wpct": None,  # set from the projection
            "burnpct": burn + recycle + miner * miner_burned,
            # State.
            "eq_price": _ratio(tao_in * alpha_in, ((alpha_in + held) / 2.0) ** 2),
            "alpha_protocol": protocol,
            "moving_price": row["SubnetMovingPrice"] / TWO32,
            "quote_weight": quote_weight,
            "registered_at": registered_at,
            "started": started,
            # `get_network_to_prune` spares a subnet in every block before `registered_at + immunity`.
            "immune_blocks": max(registered_at + immunity - (block + 1), 0),
            "unfavorable_dereg": pool_shares_refund,
            "prune_rank": None,
            "tempo": row["Tempo"],
            "epoch_in": None if next_epoch == float("inf") else int(next_epoch) - block,
            # Emission.
            "emits": bool(
                started and row["SubnetMechanism"] == 1 and row["SubtokenEnabled"] and row["NetworkRegistrationAllowed"]
            ),
            "emission_enabled": bool(row["SubnetEmissionEnabled"]),
            "share": share,
            "emission_share": gated,
            "tao_emission": (row["SubnetTaoInEmission"] + row["SubnetExcessTao"]) / RAO,
            "chain_buy": row["SubnetExcessTao"] / RAO,
            "alpha_in_emission": row["SubnetAlphaInEmission"] / RAO,
            "alpha_out_emission": row["SubnetAlphaOutEmission"] / RAO,
            "w_burn": burn,
            "w_recycle": recycle,
            "w_owner": owner,
            "w_validator": validator,
            "w_miner": miner,
            "gamma": [[target, fixed_fraction(part)] for target, part in row["SubnetGammaEmission"]],
            "miner_burned": miner_burned,
            "recycles": row["RecycleOrBurn"] == 1,
        }
    # get_network_to_prune, as a registration in the next block would find it: the lowest moving
    # price among subnets out of immunity, oldest first on a tie.
    prunable = sorted(
        (snap.subnets["SubnetMovingPrice"][i], figures[netuid]["registered_at"], netuid)
        for i, netuid in enumerate(snap.netuids)
        if figures[netuid]["immune_blocks"] == 0
    )
    for rank, (_, _, netuid) in enumerate(prunable, start=1):
        figures[netuid]["prune_rank"] = rank
    return figures


def projected(frame: Frame, order: list[int], scenarios: list[str], now: dict[int, dict]) -> dict[int, dict]:
    """What `frame` says about each subnet in each scenario, relative to the figures in `now`."""
    emitted = frame.emission.sum(axis=1)
    out = {}
    for j, netuid in enumerate(order):
        start = now[netuid]
        out[netuid] = {}
        for s, name in enumerate(scenarios):
            price = float(frame.spot[s, j])
            relative = _ratio(price, start["trading_price"]) if start["trading_price"] > 0 else 1.0
            growth = float(frame.stake_index[s, j])
            tao_in = float(frame.tao[s, j]) / RAO
            out[netuid][name] = {
                "price": price,
                "price_chg_pct": (relative - 1.0) * 100.0,
                "yield_pct": (growth - 1.0) * 100.0,  # in alpha
                "net_yield_pct": (growth * relative - 1.0) * 100.0,  # in TAO
                "tao_in": tao_in,
                # What the chain put in: the pool's growth, less what sales and gamma conversions moved.
                "tao_emission": tao_in
                - start["tao_in"]
                + float(frame.sold_tao[s, j] - frame.gamma_tao[s, j]) / RAO,
                "chain_buy": float(frame.chain_buy_tao[s, j]) / RAO,
                "emission_share": _ratio(float(frame.emission[s, j]), float(emitted[s])),
            }
    return out


def root_yield_pct(frame: Frame, scenarios: list[str], root_tao: int) -> dict[str, float]:
    """Root dividends over the frame, valued at the frame's prices, per TAO staked on root."""
    value = (frame.to_root * frame.spot).sum(axis=1)
    return {name: _ratio(float(value[s]), root_tao) * 100.0 for s, name in enumerate(scenarios)}


def locked_tao(frame: Frame) -> list[float]:
    """TAO that would stay in the pools if every staker sold, summed over subnets, per scenario."""
    pooled = frame.alpha_in + frame.staked
    locked = np.divide(frame.tao * frame.alpha_in, pooled, out=np.zeros_like(pooled), where=pooled > 0)
    return (locked.sum(axis=1) / RAO).tolist()


def _dereg_excess(tao_in: float, alpha_in: float, held: float, quote_weight: float) -> float:
    """TAO a buyer gains by buying the pool down to the alpha held, then being paid out at dissolution.

    This is the previous site's definition, kept so the field means the same:
    the purchase is costed as a constant-product trade at the trading price.
    """
    if alpha_in <= held:
        return 0.0
    gap = (alpha_in - held) / (alpha_in + held)
    return tao_in * (1.0 - (1.0 - gap) * (1.0 + (1.0 - quote_weight) / quote_weight * gap))


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0
