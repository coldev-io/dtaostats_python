"""Today's forecast keys and CSV columns, from one row's forecast group (publish.View.sim): pure.

All of them come from the run the file shows, so they match its sim group:
- price_drop_one_day% / one_week% / four_weeks%: miners_hold's price drop at 7200 / 50400 / 201600 blocks.
- net_yield_per_4week%: miners_hold's net_yield_pct at 201600 blocks.
- est_yield_per_4week% and the JSON yield_4wpct: miners_sell's est_yield_pct at 201600 blocks when MINER_SELL=all
  (its default), miners_hold's net_yield_pct when MINER_SELL=none.
ROOT_SELL is never read here: the drops and the net yield always come from miners_hold, where root sells at each
drain, and this release runs no scenario where root keeps its alpha. So the program refuses ROOT_SELL=none at
start, with either MINER_SELL (refused). A horizon that is not configured gives None (an empty cell).
"""

DROP_COLUMNS = (("price_drop_one_day%", 7200), ("price_drop_one_week%", 50400), ("price_drop_four_weeks%", 201600))
FOUR_WEEKS = 201600
KEYS = ("yield_4wpct", *(column for column, _ in DROP_COLUMNS), "net_yield_per_4week%", "est_yield_per_4week%")


def refused(choices):
    """The one error line for selling choices the forecast has no scenario for, else None: ROOT_SELL=none, whatever
    MINER_SELL is."""
    if choices.get("ROOT_SELL", "all") == "none":
        return ("ROOT_SELL=none is not supported: this release runs no scenario where root keeps its alpha; "
                "use ROOT_SELL=all")
    return None


def cells(sim, choices):
    """{key: value or None} for KEYS. sim: the row's forecast group ({output: {horizon: {cell: value}}}), or None
    when the file shows no forecast."""
    out = dict.fromkeys(KEYS)
    if sim is None:
        return out

    def cell(name, horizon, key):
        return (sim[name].get(str(horizon)) or {}).get(key)

    for column, horizon in DROP_COLUMNS:
        out[column] = cell("miners_hold", horizon, "price_drop_pct")
    out["net_yield_per_4week%"] = cell("miners_hold", FOUR_WEEKS, "net_yield_pct")
    if choices.get("MINER_SELL", "all") == "all":
        out["est_yield_per_4week%"] = cell("miners_sell", FOUR_WEEKS, "est_yield_pct")
    else:
        out["est_yield_per_4week%"] = out["net_yield_per_4week%"]
    out["yield_4wpct"] = out["est_yield_per_4week%"]
    return out
