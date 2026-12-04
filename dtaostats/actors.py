"""Actors model for the no-trading forecast (owner directive: "exclude trading but otherwise the
chain and associated actors behave normally"). Each choice is a parameter with a documented default
and the measured/traded-off rationale; see docs/ACTORS.md.

Defaults mirror the runtime's steady state so the projection does not drift into a degenerate 'void'.
"""
from __future__ import annotations
from dataclasses import dataclass


@dataclass
class Actors:
    # TAO/USD oracle: hold the last on-chain price so gamma emission keeps minting instead of dying
    # out after the feed ages. (Owner flagged the dying oracle explicitly.) We keep the gamma
    # alpha carve-out from alpha_out; its pool round-trip is modelled as net-neutral (documented).
    oracle_hold: bool = True
    # Validators keep setting weights -> MinerBurned (withheld-miner proportion) stays at its last
    # on-chain value instead of decaying to 0 in a void. Frozen per subnet.
    freeze_miner_burn: bool = True
    # Root-dividend claims (v441): stakers claim and restake. root_sell_flag already follows the
    # moving-price>1 rule from state; this toggles whether accrued root alpha is treated as sold
    # (claimed) or held. Default follows the chain's root_sell_flag; no extra forced claims.
    root_claims: str = "chain_flag"   # 'chain_flag' | 'hold' | 'all'
    # Registrations: OFF by default. On-chain, a registration burn comes with trades that take TAO
    # back out; modelling only the burn side made backtest prices worse (owner's measurement).
    registrations: bool = False
    # Emission split vector per subnet is read live and held (owners change it <=weekly).
    freeze_emission_weights: bool = True
