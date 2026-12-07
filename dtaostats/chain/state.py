"""The model's state: chain values as float64 numpy arrays, one entry per non-root subnet.

Amounts are in rao (1e-9 TAO or alpha), prices in TAO per alpha. Fixed-point
chain values keep their grid: U96F32/I96F32 values are multiples of 2^-32,
which float64 holds exactly at these magnitudes, so the chain's truncations
can be repeated with `floor32`.
"""

import copy

import numpy as np

U64_MAX = (1 << 64) - 1
TWO32 = float(1 << 32)
TWO64 = float(1 << 64)


def floor32(x):
    """Truncate to the U96F32 grid (2^-32), as the chain does when it stores or converts."""
    return np.floor(np.asarray(x, dtype=float) * TWO32) / TWO32


def weight_fraction(parts):
    """emission_weight_to_fixed (subnets/emission_weights.rs:327): u64 parts of u64::MAX -> U96F32."""
    return ((int(parts) << 32) // U64_MAX) / TWO32


# The default validator share V0 = (u64::MAX - O0) / 2 with O0 = 11796/65535 of u64::MAX
# (emission_weights.rs:47-89). Root's share of a subnet is capped by V0 * root proportion.
_O0 = (11796 * U64_MAX) // 65535
V0 = weight_fraction((U64_MAX - _O0) // 2)

BURN, RECYCLE, OWNER, VALIDATOR, MINER = range(5)   # SubnetEmissionWeights columns, in order


class State:
    """Mutable model state; `copy()` gives an independent scenario."""

    def __init__(self, snap):
        nets = snap.netuids
        S = snap.subnet
        self.block = snap.block
        self.netuids = np.array(nets, dtype=np.int64)
        self.index = {n: i for i, n in enumerate(nets)}

        def a(name, conv=float):
            return np.array([conv(S[name][n]) for n in nets], dtype=float)

        def b(name, test=bool):
            return np.array([test(S[name][n]) for n in nets], dtype=bool)

        # pool (pallets/swap) and reserves
        self.tao = a("tao_in")
        self.alpha_in = a("alpha_in")
        self.alpha_out = a("alpha_out")
        self.protocol = a("alpha_protocol")
        self.staked = a("alpha_staked")
        self.q = a("quote") / 1e18
        self.tao_res = a("tao_reservoir")
        self.alpha_res = a("alpha_reservoir")
        self.fee = a("fee_rate") / 65535.0
        self.initialized = b("pool_initialized")
        self.dynamic = np.array([S["mechanism"][n] == 1 for n in nets], dtype=bool)
        self.locked = a("subnet_locked")
        self.registered_at = a("registered_at")

        # prices
        self.ema = a("moving_price") / TWO32
        self.fast = np.array([np.nan if S["fast_price"][n] is None else S["fast_price"][n] / TWO64
                              for n in nets])
        self.gprice = a("gamma_price") / TWO64
        self.halving = a("ema_halving")

        # emission split
        self.miner_burned = a("miner_burned") / TWO32
        self.recycles_burn = np.array([S["recycle_or_burn"][n] == "Recycle" for n in nets], dtype=bool)
        self.w = np.array([[weight_fraction(x) for x in (list(S["emission_weights"][n]) + [0] * 5)[:5]]
                           for n in nets], dtype=float).reshape(len(nets), 5)
        gsum = [min(sum(sh for _, sh in S["gamma_shares"][n] or []), U64_MAX) for n in nets]
        self.gamma_frac = np.array([weight_fraction(x) for x in gsum])
        self.gamma_target_on = b("gamma_enabled")
        self.pend = {k: a(name) for k, name in (("S", "pending_server"), ("V", "pending_validator"),
                                                ("R", "pending_root"), ("O", "pending_owner"),
                                                ("G", "pending_gamma"))}

        # schedule and status
        self.tempo = a("tempo")
        self.last_epoch = a("last_epoch_block")
        self.pending_epoch_at = a("pending_epoch_at")
        self.bsls = a("blocks_since_step")
        self.null = np.array([S["consensus"][n] == "Null" for n in nets], dtype=bool)
        self.feb = np.array([-1.0 if S["first_emission_block"][n] is None else S["first_emission_block"][n]
                             for n in nets])
        self.started = self.feb >= 0
        self.subtoken = b("subtoken_enabled")
        self.reg_allowed = b("registration_allowed")
        self.emission_on = b("emission_enabled")

        # gamma: source -> [(target index or None, share parts)], and alpha awaiting conversion
        self.gamma_splits = {self.index[s]: [(self.index.get(t), sh) for t, sh in S["gamma_shares"][s]]
                             for s in nets if S["gamma_shares"][s]}
        self.unconverted = {(self.index[s], self.index.get(t)): float(v)
                            for (s, t), v in snap.unconverted.items()}

        # globals
        G = snap.glob
        self.total_issuance = float(G["total_issuance"])
        self.balances_issuance = float(G["balances_issuance"])
        self.root_tao = float(G["root_tao"])
        self.tao_weight = weight_fraction(G["tao_weight"])
        self.moving_alpha = G["moving_alpha"] / TWO32
        self.gate_bar = G["gate_bar"] / TWO64
        self.gate_exponent = G["gate_exponent"] / TWO64
        self.bar_rank = int(G["bar_rank"])
        self.bar_quantile = G["bar_quantile"] / TWO64
        self.max_epochs = int(G["max_epochs_per_block"])
        self.gamma_on = bool(G["gamma_on"])
        self.tao_usd = dict(G["tao_usd"]) if G["tao_usd"] else None

        # running totals since the snapshot (for the figures; the chain keeps no such counters)
        n = len(nets)
        self.acc = {k: np.zeros(n) for k in (
            "burned", "recycled", "chain_buy_tao", "chain_buy_alpha", "validator_alpha", "yield",
            "root_sold_alpha", "root_sold_tao", "miner_sold_alpha", "miner_sold_tao",
            "gamma_sold_alpha", "gamma_bought_alpha", "tao_emission", "alpha_injected")}

    def spot(self):
        """Pool price of every subnet (1.0 for non-dynamic ones). impls.rs:22"""
        from .pool import spot
        return np.where(self.dynamic, spot(self.q, self.tao, self.alpha_in), 1.0)

    def issuance(self):
        """get_alpha_issuance: alpha in pool + outstanding + parked in the reservoir. stake_utils.rs:34"""
        return self.alpha_in + self.alpha_out + self.alpha_res

    def held(self):
        """Alpha held by stakers and the protocol (today's dtaostats `alpha_held`)."""
        return self.staked + self.protocol

    def copy(self):
        return copy.deepcopy(self)
