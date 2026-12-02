"""Today's forecast keys and CSV columns, from one row's forecast group: pure.

The choices ROOT_SELL and MINER_SELL (meta.choices; both "all" when not given) pick the scenario that matches them:
- price_drop_one_day% / one_week% / four_weeks%: the price drop at 7200 / 50400 / 201600 blocks under root
  (ROOT_SELL=all) or none (ROOT_SELL=none).
- net_yield_per_4week%: the 4-week net yield under that same scenario.
- est_yield_per_4week% and the JSON yield_4wpct: the 4-week net yield under the scenario of both choices:
  root_miner (all, all), root (ROOT_SELL=all, MINER_SELL=none), none (none, none). The forecast has no scenario
  where the miners sell and root does not: the program refuses ROOT_SELL=none with MINER_SELL=all at start
  (refused).
The 4-week net yield of a scenario is (100 + y) x p(B+201600) / p(B) - 100, with y the observed 4-week yield at the
run's base block B: the forecast's own est_yield_pct (root_miner) or net_yield_pct (root); under none, which carries
neither, the site's net form ((1 + y/100) x (1 - d/100) - 1) x 100 on its 4-week price drop d. A horizon that is not
configured, or not reached yet, gives None (an empty cell).
"""

DROP_COLUMNS = (("price_drop_one_day%", 7200), ("price_drop_one_week%", 50400), ("price_drop_four_weeks%", 201600))
FOUR_WEEKS = 201600
KEYS = ("yield_4wpct", *(column for column, _ in DROP_COLUMNS), "net_yield_per_4week%", "est_yield_per_4week%")


def site_net(yield_4w, drop_4w):
    """The site's net 4-week yield in percent; None when either input is None."""
    if yield_4w is None or drop_4w is None:
        return None
    return ((1 + yield_4w / 100) * (1 - drop_4w / 100) - 1) * 100


def refused(choices):
    """The one error line for a pair of selling choices the forecast has no scenario for, else None."""
    if choices.get("ROOT_SELL", "all") == "none" and choices.get("MINER_SELL", "all") == "all":
        return "ROOT_SELL=none with MINER_SELL=all has no forecast scenario; use all/all, all/none or none/none"
    return None


def sell_scenarios(choices):
    """(the scenario of the price drops and the net yield, the scenario of the estimated yield)."""
    root = "root" if choices.get("ROOT_SELL", "all") == "all" else "none"
    estimate = "root_miner" if choices.get("MINER_SELL", "all") == "all" else root
    return root, estimate


def cells(sim, yield_4w, choices):
    """{key: value or None} for KEYS. sim: the row's forecast group ({scenario: {horizon: cells or None}}), or None
    when the file shows no forecast; yield_4w: the observed 4-week yield at the run's base block, or None."""
    out = dict.fromkeys(KEYS)
    if sim is None:
        return out

    def cell(scenario, horizon, key):
        found = sim[scenario].get(str(horizon))
        return None if found is None else found.get(key)

    def net(scenario):
        if scenario == "root_miner":
            return cell(scenario, FOUR_WEEKS, "est_yield_pct")
        if scenario == "root":
            return cell(scenario, FOUR_WEEKS, "net_yield_pct")
        return site_net(yield_4w, cell(scenario, FOUR_WEEKS, "price_drop_pct"))

    root, estimate = sell_scenarios(choices)
    for column, horizon in DROP_COLUMNS:
        out[column] = cell(root, horizon, "price_drop_pct")
    out["net_yield_per_4week%"] = net(root)
    out["est_yield_per_4week%"] = out["yield_4wpct"] = net(estimate)
    return out
