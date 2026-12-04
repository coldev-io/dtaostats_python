# Cross-benchmark (R15  -  "benchmark against each other... who is wrong?")

`scripts/benchmark.py` aligns two dtaostats documents by subnet and reports, per shared field, the
max/mean relative difference. The **authoritative reference is the chain itself**: `python -m
dtaostats verify` reproduces the recorded coinbase items to 0 rao, so where a document disagrees with
ours on an on-chain quantity, ours is the one that matches the runtime.

## vs the chain (authority)
`python -m dtaostats verify --blocks N`  -  SubnetTaoInEmission / ExcessTao / AlphaOutEmission /
MovingPrice exact 131/131; SubnetAlphaInEmission 0 rao on 130/131 (<=1-rao gate-ULP residual, SPEC.md).

## vs dtaostats.io, same block (9,648,509)
```
field          n     max |rel|   mean |rel|   worst
price          132   1.96e-06    1.30e-07     sn35    (dtaostats "price" rounds differently from trading_price)
trading_price  132   3.84e-16    1.12e-16     sn129   identical to float epsilon
tao_in         132   0           0             -        exact (SubnetTAO reserve)
alpha_in       132   0           0             -        exact (SubnetAlphaIn reserve)
alpha_out      132   4.53e-01    1.22e-02     sn57    differs: see below
root_prop      132   1.64e-02    1.99e-03     sn57    differs: see below
```
**Reading it:** the exact on-chain fields (tao_in, alpha_in, trading_price) match dtaostats.io to
machine epsilon. `alpha_out` and `root_prop` differ because **dtaostats.io reports a 20-block forward
simulation** (`python tokenomics.py --step 20`), not the raw block state  -  so its alpha_out/root_prop
are already projected, while ours are the exact state at the labelled block (which `verify` proves is
the chain's). The gap is the projection, and it is largest (sn57) where emission concentrates. This
is the expected, intended difference: the rebuild's premise is that the current dtaostats does not
take the gate, chain buys, eTAO and gamma into account.

## Fields we add that the current dtaostats lacks
`moving_price`, `chain_buy` (protocol buy-back TAO), `tao_in_emission` / `alpha_in_emission` /
`alpha_out_emission` (per-block coinbase), `mechanism`, `eligible`. These are the runtime-aware data
the rebuild exists to provide.

## Against another miner's P2/P3
The same harness compares any two output documents: `python scripts/benchmark.py ours.json their.json`.
Where it reports a non-trivial diff on an on-chain field, `verify` on that block settles who matches
the runtime. On the forecast fields, a diff reflects a different actors model (docs/ACTORS.md)  -  the
trade-offs are documented so a reviewer can see which assumptions drive the gap.
