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


def _idkey(rpc, pallet, item, nu):
    return "0x" + (rpc.prefix(pallet, item) + nu.to_bytes(2, "little")).hex()


def _swapkey(rpc, item, nu):
    from .xxh import twox64
    return "0x" + (rpc.prefix("Swap", item) + twox64(nu.to_bytes(2, "little")) + nu.to_bytes(2, "little")).hex()


_SUBT_MAPS = ["SubnetAlphaIn", "SubnetTAO", "SubnetAlphaOut", "SubnetMechanism", "SubnetMovingPrice",
              "MinerBurned", "SubnetEmissionEnabled", "FirstEmissionBlockNumber", "SubtokenEnabled",
              "NetworkRegistrationAllowed", "EMAPriceHalvingBlocks", "Tempo", "LastEpochBlock",
              "SubnetEmissionWeights", "SubnetGammaEmission"]
_SWAP_MAPS = ["SwapBalancer", "BalancerTaoReservoir", "BalancerAlphaReservoir"]
_SCALARS = [("SubtensorModule", "TotalIssuance"), ("SubtensorModule", "TaoWeight"),
            ("SubtensorModule", "EmissionGateBar"), ("SubtensorModule", "EmissionGateExponent"),
            ("SubtensorModule", "EmissionBarRank"), ("SubtensorModule", "SubnetMovingAlpha")]


def _netuids(rpc, at_hash):
    pfx = "0x" + rpc.prefix("SubtensorModule", "SubnetAlphaIn").hex()
    out, start = [], None
    while True:
        keys = rpc.call("state_getKeysPaged", [pfx, 1000, start, at_hash])
        if not keys:
            break
        out += [int.from_bytes(bytes.fromhex(k[len(pfx):len(pfx)+4]), "little") for k in keys]
        if len(keys) < 1000:
            break
        start = keys[-1]
    return sorted(n for n in out if n != 0)


def load(rpc: Rpc, at_hash: str, sim_block: int) -> ChainState:
    """Load end-of-block state at `at_hash` in two RPC round-trips: the netuid list, then every
    map value and scalar in one batched state_queryStorageAt. `sim_block` is the block the coinbase
    will next run for."""
    nus = _netuids(rpc, at_hash)
    keys, meta = [], []
    for item in _SUBT_MAPS:
        for nu in nus:
            keys.append(_idkey(rpc, "SubtensorModule", item, nu)); meta.append((item, nu))
    for item in _SWAP_MAPS:
        for nu in nus:
            keys.append(_swapkey(rpc, item, nu)); meta.append((item, nu))
    for pallet, item in _SCALARS:
        keys.append("0x" + rpc.prefix(pallet, item).hex()); meta.append((item, None))
    val = {}
    CH = 2000
    for i in range(0, len(keys), CH):
        chunk = keys[i:i+CH]
        changes = rpc.call("state_queryStorageAt", [chunk, at_hash])[0]["changes"]
        vm = dict(changes)
        for k in chunk:
            val[k] = vm.get(k)
    def g(item, nu):
        return val.get(_idkey(rpc, "SubtensorModule", item, nu))
    def gs(item, nu):
        return val.get(_swapkey(rpc, item, nu))
    def sc(item, n, signed=False):
        v = val.get("0x" + rpc.prefix("SubtensorModule", item).hex())
        return None if v is None else int.from_bytes(bytes.fromhex(v[2:])[:n], "little", signed=signed)
    tao = {nu: u64le(g("SubnetTAO", nu)) for nu in nus}
    cs = ChainState(
        block=sim_block,
        total_issuance=sc("TotalIssuance", 8) or 0,
        tao_weight=sc("TaoWeight", 8) or 0,
        gate_bar=sc("EmissionGateBar", 16) or 0,
        gate_exp=sc("EmissionGateExponent", 16) or (3 << 64),
        bar_rank=sc("EmissionBarRank", 2) or 32,
        moving_alpha=sc("SubnetMovingAlpha", 16, signed=True) or 1288490,
        root_tao=u64le(val.get(_idkey(rpc, "SubtensorModule", "SubnetTAO", 0))) if 0 in nus else
                 u64le(rpc.map_entries("SubtensorModule", "SubnetTAO", at_hash).get(0)),
    )
    # root_tao: SubnetTAO[0] (root). nus excludes 0; fetch it directly.
    rt = val.get(_idkey(rpc, "SubtensorModule", "SubnetTAO", 0))
    if rt is None:
        rt = rpc.storage(_idkey(rpc, "SubtensorModule", "SubnetTAO", 0), at_hash)
    cs.root_tao = u64le(rt)
    for nu in nus:
        feb = g("FirstEmissionBlockNumber", nu)
        first_block = int.from_bytes(bytes.fromhex(feb[2:])[:8], "little") if feb else None
        cs.subnets[nu] = SubnetState(
            netuid=nu, mechanism=u64le(g("SubnetMechanism", nu)),
            alpha_in=u64le(g("SubnetAlphaIn", nu)), tao=tao[nu], alpha_out=u64le(g("SubnetAlphaOut", nu)),
            alpha_reservoir=(lambda v: 0 if v is None else int.from_bytes(bytes.fromhex(v[2:])[:8], "little"))(gs("BalancerAlphaReservoir", nu)),
            tao_reservoir=(lambda v: 0 if v is None else int.from_bytes(bytes.fromhex(v[2:])[:8], "little"))(gs("BalancerTaoReservoir", nu)),
            quote_weight=(lambda v: (10**18 // 2) if v is None else int.from_bytes(bytes.fromhex(v[2:])[:8], "little"))(gs("SwapBalancer", nu)),
            moving_price=i128le(g("SubnetMovingPrice", nu), True),
            emission_weights=_emission_weights(g("SubnetEmissionWeights", nu)),
            gamma_share=_gamma_share(g("SubnetGammaEmission", nu)),
            miner_burned=i128le(g("MinerBurned", nu), False),
            tempo=u64le(g("Tempo", nu)) or 360,
            first_emission=first_block, halving=u64le(g("EMAPriceHalvingBlocks", nu)) or 201600,
            enabled=_bool(g("SubnetEmissionEnabled", nu), True),
            eligible=(g("FirstEmissionBlockNumber", nu) is not None) and _bool(g("SubtokenEnabled", nu), False) and _bool(g("NetworkRegistrationAllowed", nu), True),
            last_epoch_block=u64le(g("LastEpochBlock", nu)),
        )
    return cs

_VOLATILE = [("SubnetAlphaIn", "alpha_in"), ("SubnetTAO", "tao"), ("SubnetAlphaOut", "alpha_out"),
             ("MinerBurned", None), ("SubnetMovingPrice", None), ("LastEpochBlock", "last_epoch_block")]


def refresh(rpc: Rpc, at_hash: str, cs: ChainState, sim_block: int):
    """Update only the volatile per-block fields on an existing ChainState (serve fast path),
    in a single batched state_queryStorageAt over the cached netuid set."""
    nus = list(cs.subnets.keys())
    vol_id = ["SubnetAlphaIn", "SubnetTAO", "SubnetAlphaOut", "MinerBurned", "SubnetMovingPrice", "LastEpochBlock"]
    vol_swap = ["SwapBalancer", "BalancerTaoReservoir", "BalancerAlphaReservoir"]
    keys, meta = [], []
    for item in vol_id:
        for nu in nus:
            keys.append(_idkey(rpc, "SubtensorModule", item, nu)); meta.append((item, nu, "id"))
    for item in vol_swap:
        for nu in nus:
            keys.append(_swapkey(rpc, item, nu)); meta.append((item, nu, "swap"))
    for item in ["TotalIssuance", "EmissionGateBar"]:
        keys.append("0x" + rpc.prefix("SubtensorModule", item).hex()); meta.append((item, None, "sc"))
    keys.append(_idkey(rpc, "SubtensorModule", "SubnetTAO", 0)); meta.append(("SubnetTAO", 0, "id"))
    val = {}
    CH = 2000
    for i in range(0, len(keys), CH):
        chunk = keys[i:i+CH]
        changes = rpc.call("state_queryStorageAt", [chunk, at_hash])[0]["changes"]
        vm = dict(changes)
        for k in chunk:
            val[k] = vm.get(k)
    g = lambda item, nu: val.get(_idkey(rpc, "SubtensorModule", item, nu))
    gs = lambda item, nu: val.get(_swapkey(rpc, item, nu))
    u8 = lambda v: 0 if v is None else int.from_bytes(bytes.fromhex(v[2:])[:8], "little")
    cs.block = sim_block
    ti = val.get("0x" + rpc.prefix("SubtensorModule", "TotalIssuance").hex())
    if ti is not None:
        cs.total_issuance = int.from_bytes(bytes.fromhex(ti[2:])[:8], "little")
    gb = val.get("0x" + rpc.prefix("SubtensorModule", "EmissionGateBar").hex())
    if gb is not None:
        cs.gate_bar = int.from_bytes(bytes.fromhex(gb[2:])[:16], "little")
    cs.root_tao = u8(g("SubnetTAO", 0))
    for nu, sstate in cs.subnets.items():
        sstate.alpha_in = u8(g("SubnetAlphaIn", nu)); sstate.tao = u8(g("SubnetTAO", nu)); sstate.alpha_out = u8(g("SubnetAlphaOut", nu))
        sstate.miner_burned = i128le(g("MinerBurned", nu), False); sstate.moving_price = i128le(g("SubnetMovingPrice", nu), True)
        sstate.last_epoch_block = u8(g("LastEpochBlock", nu))
        sb = gs("SwapBalancer", nu)
        if sb is not None:
            sstate.quote_weight = u8(sb)
        sstate.tao_reservoir = u8(gs("BalancerTaoReservoir", nu)); sstate.alpha_reservoir = u8(gs("BalancerAlphaReservoir", nu))
    return cs
