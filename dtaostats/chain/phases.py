"""Receipt boundaries in coinbase/block_step.rs:13-35 and run_coinbase.rs:50-73."""

OBSERVED = "OBSERVED-H"
PRE = "PROJECTED-H+1 pre-drain receipt"
DRAIN = "post-drain"
STEP = "post-step"
END = "end-of-block"


def missing(reason):
    """Unproved value at a receipt boundary (golden-fields-p2.md:8-14,38-49)."""
    return {"missing": reason}


def common(values, reason):
    """Expose a counter only when every possible branch agrees (run_coinbase.rs:119-201)."""
    first = values[0]
    return first if all(value == first for value in values[1:]) else missing(reason)
