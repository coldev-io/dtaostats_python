"""The ported coinbase must reproduce the chain's recorded emission items from the frozen fixture,
0 rao on tao_in/excess/alpha_out/moving, and within 1 ULP on alpha_in."""
import copy
from dtaostats import simulate
from dtaostats.actors import Actors


def test_coinbase_reproduces_chain(fixture):
    data, cs = fixture
    rec = {}
    simulate.step(cs, Actors(), record=rec)
    recorded = data["recorded"]
    assert rec, "no emit subnets recorded"
    tao_bad = ain_bad = exc_bad = out_bad = mv_bad = 0
    for nu, r in rec.items():
        exp = recorded[str(nu)]
        tao_bad += (r["tao_in"] != exp["tao_in"])
        exc_bad += (r["excess"] != exp["excess"])
        out_bad += (r["alpha_out"] != exp["alpha_out"])
        mv_bad += (cs.subnets[nu].moving_price != exp["moving"])
        ain_bad += (abs(r["alpha_in"] - exp["alpha_in"]) > 1)
    assert tao_bad == 0, f"tao_in mismatches: {tao_bad}"
    assert exc_bad == 0, f"excess mismatches: {exc_bad}"
    assert out_bad == 0, f"alpha_out mismatches: {out_bad}"
    assert mv_bad == 0, f"moving_price mismatches: {mv_bad}"
    assert ain_bad == 0, f"alpha_in off by >1 ULP: {ain_bad}"


def test_alpha_in_near_exact(fixture):
    data, cs = fixture
    rec = {}
    simulate.step(cs, Actors(), record=rec)
    recorded = data["recorded"]
    exact = sum(rec[nu]["alpha_in"] == recorded[str(nu)]["alpha_in"] for nu in rec)
    assert exact >= len(rec) - 1   # at most one <=1-ULP residual per block
