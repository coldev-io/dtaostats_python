"""One-block replay against an archive node: from the state at block B, predict the
coinbase the chain recorded at B+1, per subnet, in rao.

    python scripts/replay_check.py 9638795 9638999 9640000 ...
    python scripts/replay_check.py --save tests/fixtures/replay 9638795 9638999

Checks SubnetTaoInEmission (TAO injected), SubnetExcessTao (the chain buy) and
SubnetAlphaInEmission (alpha injected) for every subnet, and EmissionGateBar where
B+1 refreshes it (B+1 a multiple of 360). Also reports the worst error on the
subnets that sell emission for gamma and on their gamma targets, and how many
subnets ran their epoch at B+1. Exits 1 if an error exceeds the bounds of
tests/test_replay.py (1.5 rao TAO in and chain buy, 3.5 rao alpha in).

Reads only globals and per-subnet maps (one query at B, one at B+1), the inputs of
chain.next_block_emission. --save writes them in the format of tests/test_replay.py:
state_<B>.json.gz plus the B+1 values merged into recorded_next_block.json.
"""
import argparse
import asyncio
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dtaostats import chain as C  # noqa: E402
from dtaostats import model  # noqa: E402
from dtaostats import scale as S  # noqa: E402
from dtaostats.rpc import RpcClient  # noqa: E402
from dtaostats.storage import (GLOBALS, SUBNET_MAPS, LiveSource, SnapshotSource,  # noqa: E402
                               fetch_state, save_snapshot)

RECORDED = ("SubnetTaoInEmission", "SubnetExcessTao", "SubnetAlphaInEmission")
MAX_RAO = {"tao_in": 1.5, "excess": 1.5, "alpha_in": 3.5}     # as tests/test_replay.py


async def capture(rpc, block: int) -> tuple[dict, dict]:
    """(meta, raw storage) of the globals and per-subnet maps at ``block``."""
    block_hash = await rpc.call("chain_getBlockHash", [block])
    spec = (await rpc.call("state_getRuntimeVersion", [block_hash]))["specVersion"]
    src = LiveSource(rpc, block_hash)
    added = await src.keys(SUBNET_MAPS["NetworksAdded"].prefix)
    netuids = sorted(int.from_bytes(k[32:34], "little") for k in added)
    keys = [it.key() for it in GLOBALS.values()]
    keys += [it.key(n.to_bytes(2, "little")) for n in netuids for it in SUBNET_MAPS.values()]
    await src.query(keys)
    return {"block": block, "hash": block_hash, "spec": spec}, src.raw


async def recorded(rpc, block: int, netuids) -> dict:
    """What the chain stored at ``block``: the three coinbase values per subnet (rao), the
    gate bar, and the subnets whose epoch ran in it."""
    block_hash = await rpc.call("chain_getBlockHash", [block])
    spec = (await rpc.call("state_getRuntimeVersion", [block_hash]))["specVersion"]
    names = RECORDED + ("LastEpochBlock",)
    keys = {(name, n): SUBNET_MAPS[name].key(n.to_bytes(2, "little")) for n in netuids
            for name in names}
    bar_key = GLOBALS["EmissionGateBar"].key()
    vals = await LiveSource(rpc, block_hash).query(list(keys.values()) + [bar_key])
    dec = {kn: (S.decode(SUBNET_MAPS[kn[0]].decoder, vals[k]) if vals[k] else 0)
           for kn, k in keys.items()}
    bar = vals[bar_key] or bytes(16)
    return {"hash": block_hash, "spec": spec,
            "EmissionGateBar": S.decode(GLOBALS["EmissionGateBar"].decoder, bar),
            "EmissionGateBarBits": "0x" + bar.hex(),
            "subnets": {str(n): [dec[(name, n)] for name in RECORDED] for n in netuids},
            "epochs": [n for n in netuids if dec[("LastEpochBlock", n)] == block]}


async def check(meta, raw, rec) -> dict:
    """Errors (rao) of next_block_emission against the recorded values."""
    b = meta["block"]
    sn = model.build(await fetch_state(SnapshotSource(raw), b, meta["hash"], meta["spec"]))
    chain = np.array([rec["subnets"][str(int(n))] for n in sn.netuid], dtype=float)
    tao_in, alpha_in, excess, bar = C.next_block_emission(sn, b + 1)
    err = {name: np.abs(ours * 1e9 - chain[:, i])
           for i, (name, ours) in enumerate((("tao_in", tao_in), ("excess", excess),
                                              ("alpha_in", alpha_in)))}
    sources = {int(n) for n, g in zip(sn.netuid, sn.gamma) if g}
    targets = {int(t) for g in sn.gamma for t, f in g if f > 0}
    gamma = np.array([int(n) in sources | targets for n in sn.netuid])
    # block B+1 runs the code stored at B: 9638796 is the first block of spec 498
    out = {"block": b + 1, "runtime": meta["spec"], "subnets": len(sn.netuid),
           "epochs": len(rec["epochs"]), "gamma_subnets": int(gamma.sum()),
           **{k: float(v.max()) for k, v in err.items()},
           "gamma_max": float(max(v[gamma].max() for v in err.values())) if gamma.any() else None,
           "receiving_tao": int((chain[:, 0] > 0).sum()), "buying": int((chain[:, 1] > 0).sum())}
    if (b + 1) % C.EMISSION_BAR_UPDATE_INTERVAL == 0:
        out["bar_rel"] = abs(bar / rec["EmissionGateBar"] - 1.0)
    return out


async def run(args):
    rows, saved = [], {}
    async with RpcClient(args.url) as rpc:
        for b in args.blocks:
            meta, raw = await capture(rpc, b)
            netuids = sorted(int.from_bytes(bytes.fromhex(k[2:])[32:34], "little")
                             for k, v in raw.items()
                             if v and k.startswith("0x" + SUBNET_MAPS["NetworksAdded"].prefix.hex()))
            rec = await recorded(rpc, b + 1, netuids)
            rows.append(await check(meta, raw, rec))
            print(json.dumps(rows[-1]), flush=True)
            if args.save:
                save_snapshot(os.path.join(args.save, f"state_{b}.json.gz"), meta, raw)
                saved[str(b + 1)] = {k: rec[k] for k in
                                     ("hash", "EmissionGateBar", "EmissionGateBarBits", "subnets")}
    if args.save:
        path = os.path.join(args.save, "recorded_next_block.json")
        old = json.load(open(path)) if os.path.exists(path) else {}
        old.update(saved)
        with open(path, "w") as f:
            json.dump(old, f, indent=0)
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("blocks", type=int, nargs="+", help="state blocks B (B+1 is predicted)")
    p.add_argument("--url", default=os.environ.get("DTAOSTATS_ARCHIVE_URL", "ws://127.0.0.1:9944"),
                   help="archive node (env DTAOSTATS_ARCHIVE_URL; default ws://127.0.0.1:9944)")
    p.add_argument("--save", metavar="DIR", help="also write test fixtures to DIR")
    args = p.parse_args(argv)
    rows = asyncio.run(run(args))
    worst = {k: max(r[k] for r in rows) for k in ("tao_in", "excess", "alpha_in")}
    gamma = [r["gamma_max"] for r in rows if r["gamma_max"] is not None]
    bars = [r["bar_rel"] for r in rows if "bar_rel" in r]
    runtimes = sorted({r["runtime"] for r in rows})
    print(f"{len(rows)} block pairs (runtime {runtimes}), max |error| (rao): tao_in {worst['tao_in']:.2f}, "
          f"excess {worst['excess']:.2f}, alpha_in {worst['alpha_in']:.2f}; "
          f"gamma sources/targets {max(gamma) if gamma else float('nan'):.2f}; "
          f"gate-bar refreshes {len(bars)}, max relative error "
          f"{max(bars) if bars else float('nan'):.1e}; "
          f"pairs with epochs {sum(r['epochs'] > 0 for r in rows)} "
          f"({sum(r['epochs'] for r in rows)} subnet epochs)")
    sys.exit(1 if any(worst[k] > MAX_RAO[k] for k in MAX_RAO) else 0)


if __name__ == "__main__":
    main()
