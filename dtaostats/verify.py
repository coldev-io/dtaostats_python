"""Check the model against the chain: from the state at block N, model block N+1 and compare
with what the chain stored in N+1.

Only values written in `on_initialize` (before that block's transactions) can be compared
exactly: the emission records, the pending payouts and the moving prices. Pool reserves
at N+1 also contain users' trades, which a no-trading model cannot know. The fast EMA is
written from the spot price right after the coinbase, so it checks the pool maths too.
"""

import logging
import time

import numpy as np

from .chain.emission import emit_set, root_proportion
from .chain.state import TWO32, TWO64, State
from .chain.step import CHAIN_ONLY, block_step

log = logging.getLogger("dtaostats.verify")

# label -> (snapshot item, tolerance in the item's unit: rao, 2^-32 steps, or relative)
CHECKS = {
    "SubnetTaoInEmission": ("tao_in_emission", 1.0),
    "SubnetAlphaInEmission": ("alpha_in_emission", 1.0),
    "SubnetExcessTao": ("excess_tao", 1.0),
    "SubnetAlphaOutEmission": ("alpha_out_emission", 0.0),
    "PendingServerEmission": ("pending_server", 1.0),
    "PendingValidatorEmission": ("pending_validator", 1.0),
    "PendingRootAlphaDivs": ("pending_root", 1.0),
    "PendingOwnerCut": ("pending_owner", 1.0),
    "PendingGammaEmission": ("pending_gamma", 1.0),
    "SubnetMovingPrice (2^-32 steps)": ("moving_price", 0.0),
    "SubnetFastMovingPrice (relative)": ("fast_price", 1e-12),
    "RootProp (2^-32 steps)": ("root_prop", 1.0),
}


def _model_values(st, rec):
    return {
        "tao_in_emission": rec["tao_in_emission"],
        "alpha_in_emission": rec["alpha_in_emission"],
        "excess_tao": rec["excess_tao"],
        "alpha_out_emission": rec["alpha_out_emission"],
        "pending_server": st.pend["S"], "pending_validator": st.pend["V"],
        "pending_root": st.pend["R"], "pending_owner": st.pend["O"], "pending_gamma": st.pend["G"],
        "moving_price": st.ema * TWO32,
        "fast_price": st.fast,
        "root_prop": root_proportion(st, st.issuance()) * TWO32,
    }


def compare(st, rec, snap_next):
    """Per check: (subnets compared, subnets within tolerance, worst difference, worst netuid)."""
    model = _model_values(st, rec)
    emit = emit_set(st)
    out = {}
    for label, (item, tol) in CHECKS.items():
        raw = snap_next.subnet[item]
        chain = np.array([np.nan if raw[n] is None else float(raw[n]) for n in st.netuids])
        if item == "fast_price":
            chain = chain / TWO64
        mask = emit & ~np.isnan(chain)
        if item.startswith("pending") or item in ("moving_price", "fast_price"):
            mask = ~np.isnan(chain) & (st.started | (item == "fast_price"))
        diff = np.abs(model[item] - chain)
        if item == "fast_price":
            diff = diff / np.maximum(np.abs(chain), 1e-30)
        diff = np.where(mask, diff, 0.0)
        ok = (diff <= tol) & mask
        worst = int(np.argmax(diff)) if len(diff) else 0
        out[label] = (int(mask.sum()), int(ok.sum()), float(diff[worst]) if len(diff) else 0.0,
                      int(st.netuids[worst]) if len(diff) else -1)
    return out


def verify(service, at=None, blocks=20, pause=0.0):
    """Model `blocks` consecutive blocks one at a time; print a table. Exit code 0 if every
    check is within tolerance on at least 95% of the comparisons."""
    node, reader = service.node, service.reader
    head = node.header(node.finalized_head())
    head_n = int(head["number"], 16)
    start = at if at is not None else head_n - blocks - 1
    t0 = time.monotonic()
    snap = reader.read(node.block_hash(start))
    totals = {k: [0, 0, 0.0, -1] for k in CHECKS}
    model_ms = 0.0
    for b in range(start + 1, start + blocks + 1):
        st = State(snap)
        t = time.monotonic()
        rec = block_step(st, b, CHAIN_ONLY)
        model_ms += (time.monotonic() - t) * 1000
        if pause:
            time.sleep(pause)
        nxt = reader.read(node.block_hash(b))
        for k, (n, ok, worst, where) in compare(st, rec, nxt).items():
            tot = totals[k]
            tot[0] += n
            tot[1] += ok
            if worst > tot[2]:
                tot[2], tot[3] = worst, where
            if n - ok:
                log.debug("block %d %s: %d/%d off, worst %.3g on sn%d", b, k, n - ok, n, worst, where)
        snap = nxt
    print(f"verify: blocks {start + 1}..{start + blocks} (each modelled from the block before); "
          f"model {model_ms / blocks:.1f} ms/block; total {time.monotonic() - t0:.1f} s")
    print(f"{'value':36} {'within tol.':>13} {'share':>7} {'worst':>10}  where")
    passed = True
    for k, (n, ok, worst, where) in totals.items():
        share = ok / n if n else 1.0
        passed &= share >= 0.95
        print(f"{k:36} {ok:>6}/{n:<6} {share:7.1%} {worst:10.3g}  {f'sn{where}' if worst else '-'}")
    return 0 if passed else 1
