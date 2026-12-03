"""The simulation against the chain itself: snapshots of two consecutive v498 blocks (9,640,439
and 9,640,440, a gate block with an epoch on sn107), saved from a finney node on 3 Dec 2026.

The block hook runs before a block's transactions, so everything the hook alone writes at
9,640,440 can be predicted from the state at 9,640,439. Pools also move with the block's trades,
so they are not compared here; Part 3's `--verify` checks those against the runtime's own code.
"""

import dataclasses
import json
from pathlib import Path

import pytest

from dtaostats.model import decode
from dtaostats.simulate import BLOCKS_PER_DAY, Chain, run

FIX = Path(__file__).parent / "fixtures"
I96F32_STEP = 2.0**-32  # SubnetMovingPrice is stored as I96F32


def load(block):
    return decode(json.loads((FIX / f"snapshot_{block}.json").read_text()))


@pytest.fixture(scope="module")
def before():
    return load(9_640_439)


@pytest.fixture(scope="module")
def after():
    return load(9_640_440)


@pytest.fixture(scope="module")
def stepped(before, after):
    chain = Chain(before, root_sells=False, miners_sell=False)
    chain.step(after.block)
    return chain


def test_moving_prices_follow_the_chain(stepped, after):
    """Fix 1: the moving prices, which set the emission shares, move every block as on chain."""
    assert stepped.gate_bar == after.gate_bar  # the bar is recomputed at this gate block
    for n, s in after.subnets.items():
        i = stepped.index[n]
        assert stepped.mp[i] == pytest.approx(s.moving_price, abs=I96F32_STEP), n
        assert stepped.fast[i] == pytest.approx(s.fast_price, rel=1e-12), n
        assert stepped.gp[i] == pytest.approx(s.gamma_price, rel=1e-12), n
        assert stepped.iss[i] == pytest.approx(s.alpha_issuance, rel=1e-12), n


def test_shares_move_with_the_pools(before):
    """Over a day the moving prices keep following the pools, so the emission shares are not
    held fixed: sn35's share moves by more than 5%."""
    chain = Chain(before, root_sells=True, miners_sell=False)
    start = chain.mp / chain.mp.sum()
    for b in range(1, BLOCKS_PER_DAY + 1):
        chain.step(before.block + b)
    end = chain.mp / chain.mp.sum()
    i = chain.index[35]
    assert abs(end[i] / start[i] - 1) > 0.05
    assert (end != start).sum() > 100


def test_the_flush_visits_the_hotkey_the_chain_visited(stepped, after):
    """The basket drain's cursor ends where the chain's did."""
    assert stepped.cursor == after.roots.cursor


def test_root_dividend_queued_without_the_take(before, after, stepped):
    """Fix 2: at sn107's epoch the validators' takes are staked to them, not queued for the
    baskets. The queue for sn107 grows by what the chain queued (to 0.02%); with the takes
    it would grow by more than 5% more."""
    def queued(queue):
        return sum(rows.get(107, 0.0) for rows in queue.values())

    chain_growth = queued(after.roots.queue) - queued(before.roots.queue)
    ours = queued(stepped.queue) - queued(before.roots.queue)
    assert ours == pytest.approx(chain_growth, rel=2e-4)
    assert before.subnets[107].pending_root > 1.05 * chain_growth


def test_the_take_is_left_out_of_each_validators_credit(before):
    chain = Chain(before, root_sells=False, miners_sell=False)
    i = chain.index[107]
    queue = {h: dict(rows) for h, rows in chain.queue.items()}
    chain.deferred_hotkeys = {}  # no fund slot: every credit is queued whole
    chain._queue_root(i, 1.0)
    added = {h: rows.get(107, 0.0) - queue.get(h, {}).get(107, 0.0) for h, rows in chain.queue.items()}
    slices = {h: net / (1 - chain.takes[h]) for h, net in chain.dividends[i]}
    total = sum(slices.values())
    for h, g in slices.items():
        # queued as whole rao, truncated (tou64!, run_coinbase.rs 962), after a share kept to
        # 32 fraction bits (run_coinbase.rs 715): within 1 rao plus 2^-32 of the α
        assert added[h] == pytest.approx(g / total * (1 - chain.takes[h]), abs=1e-9 + 2**-32), h
        assert round(added[h] * 1e9, 3) == round(added[h] * 1e9), h
    assert sum(added.values()) < 0.95


def test_gamma_mints_at_every_epoch_with_the_feed_held(before):
    """Fix 3: the TAO/USD feed is held at its last value, so the mint never finds it stale."""
    _, stats = run(before, root_sells=True, miners_sell=False, days=(1,))
    assert stats.gamma_due > 100
    assert stats.gamma_minted == stats.gamma_due


def test_without_the_held_feed_gamma_stops_after_300_blocks(before):
    """What the chain does with no feed (mint_tao_usd_price: TaoUsdPriceUnavailable)."""
    stale = dataclasses.replace(before, tao_usd_oracle=False)
    _, stats = run(stale, root_sells=True, miners_sell=False, days=(1,))
    assert 0 < stats.gamma_minted < stats.gamma_due / 10


def test_root_selling_sells_what_reaches_the_baskets(before):
    none, quiet = run(before, root_sells=False, miners_sell=False, days=(1,))
    chain, sold = run(before, root_sells=True, miners_sell=False, days=(1,))
    assert quiet.root_sold == 0 and sold.root_sold > 0
    assert sum(chain[n][0] > none[n][0] for n in chain) > 100


def test_a_claim_burns_the_shares_the_deposit_minted(before):
    """The assumed claims burn the shares each deposit minted (claim_root.rs 981-987), so no
    fund's share count grows while its α is sold, and none can pass u64 (claim_root.rs 250-252)."""
    chain = Chain(before, root_sells=True, miners_sell=False)
    start = dict(chain.basket_shares)
    burned = []
    for b in range(1, 721):
        chain.emission(before.block + b)
        chain.epochs(before.block + b)
        chain.flush()
        chain.prices(before.block + b)
        if chain.minted:
            hotkey, minted = chain.minted[:2]
            grown = chain.basket_shares[hotkey]
            chain.transactions(before.block + b)
            burned.append(grown - chain.basket_shares[hotkey] == minted)
        else:
            chain.transactions(before.block + b)
    assert len(burned) > 100 and all(burned)
    assert all(chain.basket_shares[h] <= start.get(h, 0) for h in chain.basket_shares)
    assert chain.stats.shares_burned > 0


# Found by stepping Part 2 and Part 3 block by block from 9,640,423.


def test_the_moving_price_keeps_32_fraction_bits(before):
    """SubnetMovingPrice is stored as I96F32 (stake_utils.rs 84-87), so each block truncates it."""
    chain = Chain(before, root_sells=False, miners_sell=False)
    for b in range(1, 4):
        chain.step(before.block + b)
    scaled = chain.mp[chain.ema_mask] * 2.0**32
    assert (scaled == scaled.round()).all()


def test_emission_adds_the_tao_and_moves_the_weights_not_the_price(before):
    """adjust_protocol_liquidity (swap impls.rs 99-171): the pool takes the τ and α in as they
    are, and the balancer weights move so that the price stays (balancer.rs 259-295)."""
    chain = Chain(before, root_sells=False, miners_sell=False)
    T0, factor0 = chain.T.copy(), chain.factor.copy()
    price0 = factor0 * chain.T / chain.A
    chain.emission(before.block + 1)
    price1 = chain.factor * chain.T / chain.A
    grew = chain.T > T0
    assert grew.sum() > 100  # 104 at this block
    same = abs(price1 / price0 - 1) < 1e-12  # the rest buy α with excess τ, which moves the price
    assert (same & grew).sum() >= 50  # 56 at this block
    assert (chain.factor[grew] != factor0[grew]).any()


def test_a_sale_uses_the_balancer_weights():
    """exp_base_quote (balancer.rs 139-208): τ out = T (1 - (A / (A + Δα))^(w_base/w_quote))."""
    from dtaostats.simulate import _buy_out, _sale_out

    T, A, d = 500.0, 15_000.0, 12.0
    assert _sale_out(T, A, d, 1.0) == pytest.approx(T * d / (A + d), rel=1e-14)
    assert _sale_out(T, A, d, 1.0000025) == pytest.approx(T * (1 - (A / (A + d)) ** 1.0000025), rel=1e-12)
    assert _sale_out(T, A, d, 1.0000025) > _sale_out(T, A, d, 1.0)
    assert _buy_out(T, A, 3.0, 1.0) == pytest.approx(A * 3.0 / (T + 3.0), rel=1e-14)


def test_the_alpha_fee_is_sold_into_the_pool_for_the_author(before):
    """settle_alpha_fee_to_author (stake_utils.rs 1138-1162): the fee α is sold into the same
    pool, so the whole input ends up in the pool and the author's τ leaves it."""
    chain = Chain(before, root_sells=False, miners_sell=False)
    i = chain.index[120]
    A0, T0 = chain.A[i], chain.T[i]
    out = chain._sell(i, 36.0, 0.0005)
    assert chain.A[i] == pytest.approx(A0 + 36.0, rel=1e-15)
    assert T0 - chain.T[i] > out


def test_a_deferred_dividend_splits_in_whole_rao(before):
    """record_deferred_dividend (deferred_dividends.rs 108-113): the queued part is alpha x
    root / total rounded down (mul_div_u64, claim_root.rs 143), the fund's share the rest.
    Seen on chain at block 9,640,599: 4 rao to the fund where floats gave 3.18. The fund's
    share mints no shares, so it stays in the basket and is not sold."""
    chain = Chain(before, root_sells=False, miners_sell=False)
    hotkey = next(h for h, k in chain.deferred_hotkeys.items() if k and chain.cash.get(h, 0) > 0)
    i = chain.index[84]
    before_hold = chain._holding(hotkey)[i]
    chain.credits = []
    chain._enqueue_root_dividend(hotkey, i, 1e-6)  # 1,000 rao
    fund = (chain._holding(hotkey)[i] - before_hold) * 1e9
    assert fund > 0 and abs(fund - round(fund)) < 1e-3
    assert chain.credits == []
