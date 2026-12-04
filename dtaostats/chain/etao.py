from .emission import alpha_issuance, root_proportion
from .fixed import U64_MAX, udiv, umul, whole_rao


def canonical_weights() -> tuple[int, ...]:
    """runtime/src/lib.rs:1057,1138; subnets/emission_weights.rs:229-262."""
    owner = 11_796 * U64_MAX // 65_535
    validator = (U64_MAX - owner) // 2
    return 0, 0, owner, validator, U64_MAX - owner - validator


def accrue_split(block: int, *, alpha_out_q32: int, weights: tuple[int, ...] | None,
                 gamma_targets: tuple[tuple[int, int], ...], root_allowed: bool,
                 root_tao: int, tao_weight_parts: int, alpha_in: int, alpha_reservoir: int,
                 state: dict[str, int]) -> dict:
    """run_coinbase.rs:313-406; coinbase/alpha.rs:7-22,38-58; alpha-assets/src/lib.rs:357-387.

    state holds the post-pool, pre-participant balances named below (u64).
    Returned state is before the epoch drain. All caller inputs remain reusable.
    """
    defaults = canonical_weights()
    slots = defaults if weights is None else (tuple(weights) + (0,) * 5)[:5]
    fractions = [udiv(parts, U64_MAX, 32) for parts in slots]
    burn, recycle, owner, validators, miners = [umul(alpha_out_q32, f, 32) for f in fractions]
    minted = whole_rao(alpha_out_q32)
    recycled = whole_rao(recycle)
    outstanding = max(0, min(U64_MAX, state["SubnetAlphaOut"] + minted) - recycled)
    issuance = alpha_issuance(alpha_in, outstanding, alpha_reservoir)
    proportion = root_proportion(root_tao, tao_weight_parts, issuance)
    baseline = umul(proportion, udiv(defaults[3], U64_MAX, 32), 32)
    root_share = min(fractions[3], baseline)
    root = min(validators, umul(alpha_out_q32, root_share, 32))
    gamma_parts = min(U64_MAX, sum(parts for _, parts in gamma_targets))
    gamma = umul(alpha_out_q32, udiv(gamma_parts, U64_MAX, 32), 32)

    split = dict(burn=whole_rao(burn), recycle=recycled, owner=whole_rao(owner),
                 validator_local=whole_rao(validators - root), miner=whole_rao(miners),
                 root_pending=whole_rao(root) if root_allowed else 0,
                 root_recycled=0 if root_allowed else whole_rao(root), gamma_pending=whole_rao(gamma))
    increments = {
        "PendingServerEmission": split["miner"], "PendingValidatorEmission": split["validator_local"],
        "PendingRootAlphaDivs": split["root_pending"], "PendingGammaEmission": split["gamma_pending"],
        "PendingOwnerCut": split["owner"], "SubnetOwnerCutAccrued": split["owner"],
        "AlphaBurned": split["burn"], "AlphaRecycled": recycled + split["root_recycled"],
    }
    after = {name: min(U64_MAX, state[name] + delta) for name, delta in increments.items()}
    after["SubnetAlphaOutEmission"] = minted
    after["SubnetAlphaOut"] = max(0, outstanding - split["root_recycled"])
    after["TotalAlphaIssuance"] = max(0, min(U64_MAX, state["TotalAlphaIssuance"] + minted)
                                      - recycled - split["root_recycled"])
    return dict(label="PROJECTED", block=block + 1, etao_weight_parts=tuple(map(str, slots)),
                etao_gamma_target_parts=tuple((n, str(p)) for n, p in gamma_targets),
                root_prop_at_split=proportion, root_share=root_share,
                split_alpha_rao={name: str(amount) for name, amount in split.items()},
                dust_rao=str(minted - sum(split.values())),
                before_epoch_rao={name: str(amount) for name, amount in after.items()})
