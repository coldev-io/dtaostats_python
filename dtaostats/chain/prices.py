"""Moving prices, updated once per block after the coinbase and the epochs.

spec 498: coinbase/block_step.rs:55 update_moving_prices -> staking/stake_utils.rs:53-137
  slow EMA   SubnetMovingPrice (I96F32): weight SubnetMovingAlpha * b / (b + halving blocks),
             b = blocks since the subnet started; tracks min(spot, 1). Feeds the TAO shares.
  fast EMA   SubnetFastMovingPrice (U64F64): weight ln2 / 600; tracks spot. Gamma price bands.
  gamma      SubnetGammaPrice (U64F64): falls to spot at once, rises like the fast EMA but at
             most by its own value times that weight. Values gamma mints.
"""

import numpy as np

from .state import TWO64, floor32

W_FAST = 21310514408671092 / TWO64        # U64F64(ln 2) / 600, stake_utils.rs:100


def update(st, block, spot, k=1):
    """Advance the three series by `k` blocks ending at `block`, using the post-coinbase spot."""
    # Slow EMA: dynamic, started subnets. The chain stores it truncated to 2^-32, so a rise
    # smaller than one grid step per block is lost and a fall always moves at least one step.
    started = st.dynamic & st.started
    b = np.maximum(block - (st.feb - 1.0), 0.0)
    alpha = st.moving_alpha * b / (b + st.halving)
    if k > 1:
        alpha = -np.expm1(k * np.log1p(-alpha))
    new = alpha * np.minimum(spot, 1.0) + (1.0 - alpha) * np.maximum(st.ema, 0.0)
    st.ema = np.where(started, floor32(new), st.ema)

    # Fast EMA: every dynamic subnet; starts at spot.
    w = W_FAST if k == 1 else -np.expm1(k * np.log1p(-W_FAST))
    fresh = np.isnan(st.fast)
    st.fast = np.where(st.dynamic, np.where(fresh, spot, st.fast + (spot - np.where(fresh, 0.0, st.fast)) * w),
                       st.fast)

    # Gamma price: every subnet.
    g = st.gprice
    rise = np.minimum(np.maximum(spot - g, 0.0), g)
    st.gprice = np.where(g == 0, spot, np.minimum(g + rise * w, spot))
