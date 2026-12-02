from .emission import alpha_issuance, root_proportion
from .fixed import Q32, udiv, umul, whole_rao


def injection_terms(block: int, *, tao_award_q32: int, alpha_emission_rao: int, spot_q64: int,
                    root_tao: int, tao_weight_parts: int, alpha_in: int, alpha_out: int,
                    alpha_reservoir: int) -> dict:
    """run_coinbase.rs:105-110,248-286,295-311. Pre-buy budgets for one eligible subnet."""
    issuance = alpha_issuance(alpha_in, alpha_out, alpha_reservoir)
    proportion = root_proportion(root_tao, tao_weight_parts, issuance)
    out = alpha_emission_rao * Q32
    cap = umul(proportion, out, 32)
    price = spot_q64 >> 32
    alpha = udiv(tao_award_q32, price, 32)
    tao = tao_award_q32
    if alpha > cap:
        alpha = cap
        tao = umul(alpha, price, 32)
    excess = max(0, tao_award_q32 - tao)
    return dict(label="PROJECTED", block=block + 1, root_prop=proportion, cap_q32=cap,
                tao_in_q32=tao, alpha_in_q32=alpha, excess_tao_q32=excess, alpha_out_q32=out,
                tao_in_rao=str(whole_rao(tao)), alpha_in_rao=str(whole_rao(alpha)),
                excess_tao_rao=str(whole_rao(excess)), alpha_out_rao=str(alpha_emission_rao))
