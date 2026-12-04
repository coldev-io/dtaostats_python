"""dtaostats CLI: once | serve | verify. Depends only on numpy (+ stdlib)."""
from __future__ import annotations
import argparse
import json
import os
import sys
import time
from .chain import Rpc
from .loader import load, refresh
from .actors import Actors
from . import simulate_fast, output


def _document(cs, horizons, actors):
    base, fo = simulate_fast.forecast_from(cs, horizons, actors) if horizons else ({}, {})
    return output.build_document(cs, base, fo, horizons or [], time.time())


def _write(doc, out_dir, stdout):
    if stdout:
        json.dump(doc, sys.stdout)
        sys.stdout.write("\n")
        return
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, ".dtaostats.json.tmp")
    with open(tmp, "w") as f:
        json.dump(doc, f)
    os.replace(tmp, os.path.join(out_dir, "dtaostats.json"))
    with open(os.path.join(out_dir, "dtaostats.csv"), "w") as f:
        f.write(output.to_csv(doc))


def cmd_once(a, rpc):
    at = a.at if a.at is not None else rpc.header_number(rpc.finalized_hash())
    h = rpc.block_hash(at)
    cs = load(rpc, h, at + 1)
    doc = _document(cs, a.horizons, Actors())
    doc["block"] = at
    _write(doc, a.out, a.stdout)
    sys.stderr.write(f"wrote block {at}: {len([k for k in doc if k.startswith('sn')])} subnets\n")


def cmd_serve(a, rpc):
    import threading, copy
    yields = {"base": {}, "out": {}}
    lock = threading.Lock()
    cs_box = {"cs": None, "block": -1}

    def forecaster():
        while a.horizons:
            with lock:
                cs = copy.deepcopy(cs_box["cs"]) if cs_box["cs"] is not None else None
            if cs is None:
                time.sleep(2.0); continue
            base, out = simulate_fast.forecast_from(cs, a.horizons, Actors())
            with lock:
                yields["base"], yields["out"] = base, out
            time.sleep(max(a.forecast_interval, 1))

    if a.horizons:
        threading.Thread(target=forecaster, daemon=True).start()

    cs = None
    last = -1
    loaded_at = -10**9
    while True:
        n = rpc.header_number(rpc.finalized_hash())
        if n == last:
            time.sleep(a.poll); continue
        h = rpc.block_hash(n)
        if cs is None or (n - loaded_at) >= a.reload:
            cs = load(rpc, h, n + 1); loaded_at = n
        else:
            refresh(rpc, h, cs, n + 1)
        with lock:
            cs_box["cs"], cs_box["block"] = cs, n
            base, out = dict(yields["base"]), dict(yields["out"])
        doc = output.build_document(cs, base, out, a.horizons or [], time.time())
        doc["block"] = n
        _write(doc, a.out, False)
        sys.stderr.write(f"block {n} written ({len([k for k in doc if k.startswith('sn')])} subnets)\n")
        last = n
        time.sleep(a.poll)


def cmd_verify(a, rpc):
    from .verify import verify_block
    end = a.at if a.at is not None else rpc.header_number(rpc.finalized_hash()) - 5
    bad = 0
    for N in range(end - a.blocks + 1, end + 1):
        n, ok = verify_block(rpc, N)
        exact = all(ok[k] == n for k in ("tao_in", "excess", "alpha_out", "moving"))
        ai = ok["alpha_in"]
        line = f"block {N}: " + " ".join(f"{k}={ok[k]}/{n}" for k in ok)
        print(("OK  " if exact and ai >= n - 1 else "FAIL ") + line)
        if not (exact and ai >= n - 1):
            bad += 1
    sys.exit(1 if bad else 0)


def main():
    p = argparse.ArgumentParser("dtaostats")
    p.add_argument("--rpc", default=None, help="subtensor JSON-RPC URL (env DTAOSTATS_RPC_URL)")
    sub = p.add_subparsers(dest="cmd", required=True)
    def add_common(q):
        q.add_argument("--out", default="out")
        q.add_argument("--horizons", type=lambda s: [int(x) for x in s.split(",")] if s else [],
                       default=[7200, 50400, 201600])
    o = sub.add_parser("once"); add_common(o); o.add_argument("--at", type=int, default=None)
    o.add_argument("--stdout", action="store_true")
    sv = sub.add_parser("serve"); add_common(sv)
    sv.add_argument("--poll", type=float, default=2.0); sv.add_argument("--reload", type=int, default=600)
    sv.add_argument("--forecast-interval", dest="forecast_interval", type=int, default=300)
    v = sub.add_parser("verify"); v.add_argument("--blocks", type=int, default=5); v.add_argument("--at", type=int, default=None)
    a = p.parse_args()
    rpc = Rpc(a.rpc) if a.rpc else Rpc()
    {"once": cmd_once, "serve": cmd_serve, "verify": cmd_verify}[a.cmd](a, rpc)


if __name__ == "__main__":
    main()
