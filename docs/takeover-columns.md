# The takeover columns of the original CSV

The original CSV ends with a block of columns that have no description
anywhere on the site: `TH`, `TH0f`, `w2`, `X1`, `X2`, `stakef`, `phi`,
`adebt`, `abought`, `underwater`, `F`, `gain`, `gain100` … `gain140000`.
They were reverse-engineered from its 128 rows at block 9630140
(`tests/fixtures/dtaostats_io_9630140.csv`). Every one of them depends only
on the pool (alpha_in x, tao_in y, weight w) and a TAO budget TH. The
`gain<N>` columns are the same computation for TH = N, and `gain` =
`gain3000`.

With t = TH/y, φ = min(5 %, t), s = t − φ and a = (1 − φ)^(1/w), which is
the inverse price factor of buying a fraction φ of the pool's alpha in a
balancer pool:

| column | formula | max error vs original |
| --- | --- | --- |
| `TH` | budget, 3000 τ (`--takeover-tao`) | exact |
| `TH0f` | t = TH / tao_in | exact |
| `w2` | balancer TAO weight | exact |
| `phi` | φ = min(0.05, t) | 1e-14 |
| `stakef` | s = t − φ | exact |
| `adebt` | φ · alpha_in | 1e-14 |
| `X1` | a / (a + s) | 3e-15 |
| `X2` | (1 + s) / (a + s) | 2e-16 |
| `abought` | alpha_in · (1 − (1−φ)^(1/(1−w))) · (X1/(1+s))^(1/(2(1−w))); at w = 0.5 this is alpha_in · X1 · (1 − 1/X2) | 7e-10 (exact at w = 0.5) |
| `underwater` | abought < adebt | 128/128 |

Pools deviate from w = 0.5 by at most 2e-7, so how w enters the exponents
of `abought` cannot be pinned down beyond 1e-9.

## F and gain

`F` and `gain` are not reproduced. The data does pin down the following:

* gain = tao_in · (1 − F) exactly, so gain is in TAO and F is a TAO ratio.
* For t ≤ 5 % (s = 0), F = 1 + t and gain = −TH: the whole budget is lost.
* For s > 0, F is one universal function of s: all 703 (subnet, budget)
  points fall on one curve. F tends to (1−φ)² for large s and has a
  shallow minimum of about 0.9017 near s ≈ 50.
* F ≈ X1·(1 + t) − D(s), where X1·(1+t) is a pro-rata share of the TAO pot
  y + TH. D is small (≤ 0.019). D(a+s) grows like φ(1−φ)a·ln((a+s)/a) for
  large s, which points at a continuous (integrated) process.

The best closed form found has a maximum error of 7e-5 in F, which is up to
about 13 τ of gain on the deepest pools. It is a fit, not their formula, so
it is not emitted.
