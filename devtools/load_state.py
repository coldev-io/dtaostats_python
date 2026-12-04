"""Dev loader: build a dtaostats.state.ChainState from a finney block hash via the RPC helper."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc
from dtaostats.state import ChainState, SubnetState

EMISSION_ONE = (1 << 64) - 1
_OWNER = 11796 * EMISSION_ONE // 65535
_VAL = (EMISSION_ONE - _OWNER) // 2
_DEFAULT_WEIGHTS = (0, 0, _OWNER, _VAL, EMISSION_ONE - _OWNER - _VAL)


def _i128(h, signed):
    return 0 if h is None else int.from_bytes(bytes.fromhex(h[2:])[:16], "little", signed=signed)

def _sv(item, at, n, signed=False, pallet="SubtensorModule"):
    v = rpc.rpc("state_getStorage", ["0x" + rpc.prefix(pallet, item).hex(), at])
    return None if v is None else int.from_bytes(bytes.fromhex(v[2:])[:n], "little", signed=signed)

def _bool(h, d):
    return d if h is None else bytes.fromhex(h[2:])[:1] == b"\x01"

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
        total += int.from_bytes(b[i+2:i+10], "little")   # (u16 netuid, u64 share)
        i += 10
    return total


def load(block_number):
    h = rpc.block_hash(block_number)
    m = lambda item: rpc.map_entries("SubtensorModule", item, h, 4)
    sm = lambda item, n: rpc.swap_map_entries(item, h, n)
    ain = m("SubnetAlphaIn"); tao = m("SubnetTAO"); aout = m("SubnetAlphaOut")
    mech = m("SubnetMechanism"); mp = m("SubnetMovingPrice"); mb = m("MinerBurned")
    en = m("SubnetEmissionEnabled"); first = m("FirstEmissionBlockNumber")
    subtok = m("SubtokenEnabled"); regok = m("NetworkRegistrationAllowed")
    halv = m("EMAPriceHalvingBlocks"); tempo = m("Tempo"); lastep = m("LastEpochBlock")
    ew = m("SubnetEmissionWeights"); gamma = m("SubnetGammaEmission")
    sbal = sm("SwapBalancer", 8); tresv = sm("BalancerTaoReservoir", 8); aresv = sm("BalancerAlphaReservoir", 8)

    cs = ChainState(
        block=block_number + 1,     # we load end-of-N state to simulate block N+1
        total_issuance=_sv("TotalIssuance", h, 8) or 0,
        tao_weight=_sv("TaoWeight", h, 8) or 0,
        gate_bar=_sv("EmissionGateBar", h, 16) or 0,
        gate_exp=_sv("EmissionGateExponent", h, 16) or (3 << 64),
        bar_rank=_sv("EmissionBarRank", h, 2) or 32,
        moving_alpha=_sv("SubnetMovingAlpha", h, 16, signed=True) or 1288490,
        root_tao=rpc.u64le(tao.get(0)),
    )
    for nu in sorted(set(ain) | set(aout)):
        if nu == 0:
            continue
        feb = first.get(nu)
        first_block = int.from_bytes(bytes.fromhex(feb[2:])[:8], "little") if feb else None
        eligible = (nu in first) and _bool(subtok.get(nu), False) and _bool(regok.get(nu), True)
        cs.subnets[nu] = SubnetState(
            netuid=nu, mechanism=rpc.u64le(mech.get(nu)),
            alpha_in=rpc.u64le(ain.get(nu)), tao=rpc.u64le(tao.get(nu)), alpha_out=rpc.u64le(aout.get(nu)),
            alpha_reservoir=aresv.get(nu, 0), tao_reservoir=tresv.get(nu, 0),
            quote_weight=sbal.get(nu) or (10**18 // 2),
            moving_price=_i128(mp.get(nu), True),
            emission_weights=_emission_weights(ew.get(nu)),
            gamma_share=_gamma_share(gamma.get(nu)),
            miner_burned=_i128(mb.get(nu), False),
            tempo=rpc.u64le(tempo.get(nu)) or 360,
            first_emission=first_block, halving=rpc.u64le(halv.get(nu)) or 201600,
            enabled=_bool(en.get(nu), True), eligible=eligible,
            last_epoch_block=rpc.u64le(lastep.get(nu)),
        )
    return cs
