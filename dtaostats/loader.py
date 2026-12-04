"""Build a ChainState from a subtensor node at a block (shipped; uses chain.Rpc, stdlib only)."""
from __future__ import annotations
from .chain import Rpc, u64le, i128le
from .state import ChainState, SubnetState

EMISSION_ONE = (1 << 64) - 1
_OWNER = 11796 * EMISSION_ONE // 65535
_VAL = (EMISSION_ONE - _OWNER) // 2
_DEFAULT_WEIGHTS = (0, 0, _OWNER, _VAL, EMISSION_ONE - _OWNER - _VAL)


def _compact_len(b, i):
    flag = b[i] & 0b11
    if flag == 0:
        return b[i] >> 2, i + 1
    if flag == 1:
        return int.from_bytes(b[i:i+2], "little") >> 2, i + 2
    if flag == 2:
        return int.from_bytes(b[i:i+4], "little") >> 2, i + 4
    n = (b[i] >> 2) + 4
    return int.from_bytes(b[i+1:i+1+n], "little"), i + 1 + n


def _emission_weights(h):
    if h is None:
        return _DEFAULT_WEIGHTS
    b = bytes.fromhex(h[2:])
    ln, i = _compact_len(b, 0)
    w = [int.from_bytes(b[i+8*k:i+8*k+8], "little") for k in range(ln)]
    while len(w) < 5:
        w.append(0)
    return tuple(w[:5])


def _gamma_share(h):
    if h is None:
        return 0
    b = bytes.fromhex(h[2:])
    ln, i = _compact_len(b, 0)
    total = 0
    for _ in range(ln):
        total += int.from_bytes(b[i+2:i+10], "little")
        i += 10
    return total


def _bool(h, d):
    return d if h is None else bytes.fromhex(h[2:])[:1] == b"\x01"


def load(rpc: Rpc, at_hash: str, sim_block: int) -> ChainState:
    """Load end-of-block state at `at_hash`; `sim_block` is the block the coinbase will next run for."""
    m = lambda item: rpc.map_entries("SubtensorModule", item, at_hash)
    ain = m("SubnetAlphaIn"); tao = m("SubnetTAO"); aout = m("SubnetAlphaOut")
    mech = m("SubnetMechanism"); mp = m("SubnetMovingPrice"); mb = m("MinerBurned")
    en = m("SubnetEmissionEnabled"); first = m("FirstEmissionBlockNumber")
    subtok = m("SubtokenEnabled"); regok = m("NetworkRegistrationAllowed")
    halv = m("EMAPriceHalvingBlocks"); tempo = m("Tempo"); lastep = m("LastEpochBlock")
    ew = m("SubnetEmissionWeights"); gamma = m("SubnetGammaEmission")
    sbal = rpc.swap_map("SwapBalancer", at_hash, 8)
    tresv = rpc.swap_map("BalancerTaoReservoir", at_hash, 8)
    aresv = rpc.swap_map("BalancerAlphaReservoir", at_hash, 8)

    cs = ChainState(
        block=sim_block,
        total_issuance=rpc.value("SubtensorModule", "TotalIssuance", at_hash, 8) or 0,
        tao_weight=rpc.value("SubtensorModule", "TaoWeight", at_hash, 8) or 0,
        gate_bar=rpc.value("SubtensorModule", "EmissionGateBar", at_hash, 16) or 0,
        gate_exp=rpc.value("SubtensorModule", "EmissionGateExponent", at_hash, 16) or (3 << 64),
        bar_rank=rpc.value("SubtensorModule", "EmissionBarRank", at_hash, 2) or 32,
        moving_alpha=rpc.value("SubtensorModule", "SubnetMovingAlpha", at_hash, 16, signed=True) or 1288490,
        root_tao=u64le(tao.get(0)),
    )
    for nu in sorted(set(ain) | set(aout)):
        if nu == 0:
            continue
        feb = first.get(nu)
        first_block = int.from_bytes(bytes.fromhex(feb[2:])[:8], "little") if feb else None
        cs.subnets[nu] = SubnetState(
            netuid=nu, mechanism=u64le(mech.get(nu)),
            alpha_in=u64le(ain.get(nu)), tao=u64le(tao.get(nu)), alpha_out=u64le(aout.get(nu)),
            alpha_reservoir=aresv.get(nu, 0), tao_reservoir=tresv.get(nu, 0),
            quote_weight=sbal.get(nu) or (10**18 // 2),
            moving_price=i128le(mp.get(nu), True),
            emission_weights=_emission_weights(ew.get(nu)),
            gamma_share=_gamma_share(gamma.get(nu)),
            miner_burned=i128le(mb.get(nu), False),
            tempo=u64le(tempo.get(nu)) or 360,
            first_emission=first_block, halving=u64le(halv.get(nu)) or 201600,
            enabled=_bool(en.get(nu), True),
            eligible=(nu in first) and _bool(subtok.get(nu), False) and _bool(regok.get(nu), True),
            last_epoch_block=u64le(lastep.get(nu)),
        )
    return cs


_VOLATILE = [("SubnetAlphaIn", "alpha_in"), ("SubnetTAO", "tao"), ("SubnetAlphaOut", "alpha_out"),
             ("MinerBurned", None), ("SubnetMovingPrice", None), ("LastEpochBlock", "last_epoch_block")]


def refresh(rpc: Rpc, at_hash: str, cs: ChainState, sim_block: int):
    """Update only the volatile per-block fields on an existing ChainState (serve fast path)."""
    ain = rpc.map_entries("SubtensorModule", "SubnetAlphaIn", at_hash)
    tao = rpc.map_entries("SubtensorModule", "SubnetTAO", at_hash)
    aout = rpc.map_entries("SubtensorModule", "SubnetAlphaOut", at_hash)
    mb = rpc.map_entries("SubtensorModule", "MinerBurned", at_hash)
    mp = rpc.map_entries("SubtensorModule", "SubnetMovingPrice", at_hash)
    lastep = rpc.map_entries("SubtensorModule", "LastEpochBlock", at_hash)
    sbal = rpc.swap_map("SwapBalancer", at_hash, 8)
    tresv = rpc.swap_map("BalancerTaoReservoir", at_hash, 8)
    aresv = rpc.swap_map("BalancerAlphaReservoir", at_hash, 8)
    cs.block = sim_block
    cs.total_issuance = rpc.value("SubtensorModule", "TotalIssuance", at_hash, 8) or cs.total_issuance
    cs.gate_bar = rpc.value("SubtensorModule", "EmissionGateBar", at_hash, 16) or cs.gate_bar
    cs.root_tao = u64le(tao.get(0))
    for nu, s in cs.subnets.items():
        s.alpha_in = u64le(ain.get(nu)); s.tao = u64le(tao.get(nu)); s.alpha_out = u64le(aout.get(nu))
        s.miner_burned = i128le(mb.get(nu), False); s.moving_price = i128le(mp.get(nu), True)
        s.last_epoch_block = u64le(lastep.get(nu))
        s.quote_weight = sbal.get(nu) or s.quote_weight
        s.tao_reservoir = tresv.get(nu, 0); s.alpha_reservoir = aresv.get(nu, 0)
    return cs
