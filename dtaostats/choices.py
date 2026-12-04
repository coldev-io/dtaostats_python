"""The modelling choices: where the site counts a legacy key one way and the chain keeps its own number, a setting
picks which one the legacy key (and today's CSV column) follows. `observed` carries the chain's own numbers whatever
the choice, but for five keys made from the chosen inputs: alpha_burned_pct follows ALPHA_OUT and ALPHA_BURNED;
alpha_held_rao, eq_price, low_ratio_pct and liq_ratio_pct follow ALPHA_HELD.

Pure: parse() reads only the mapping it is handed (the program hands it the environment once, at start); nothing here
reads the environment, at import or later. as_meta() is what meta.choices records, and parse(as_meta()) gives the
same choices back.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields

# setting -> (allowed values, default). "site" is today's site definition; the other value is the chain's own number.
# The default is today's site value, except where the site is provably wrong against the chain at the live release
# (a named chain fix, or a type cut that loses data): there it is the chain's value, and the option restores the
# site's.
OPTIONS = {
    # chain: SubnetAlphaOut; site: SubnetAlphaOut plus the site's fixed patch by netuid (fields.SITE_ALPHA_OUT_PATCH).
    # The chain carries its own correction since runtime 446, so the site's patch counts it twice: the default is the
    # chain's value.
    "ALPHA_OUT": (("chain", "site"), "chain"),
    # site: the alpha staked on the subnet plus the protocol's (TotalAlphaStaked + SubnetProtocolAlpha);
    # unburned: the subnet's outstanding alpha less the burned-alpha counter (SubnetAlphaOut - AlphaBurned)
    "ALPHA_HELD": (("site", "unburned"), "site"),
    # site: the legacy alpha_out (ALPHA_OUT) less the site's alpha_held; counter: the chain's burned-alpha counter
    # (AlphaBurned)
    "ALPHA_BURNED": (("site", "counter"), "site"),
    # site: R w / (R w + alpha_in + alpha_out), R = root's SubnetTAO, w = TaoWeight, with the legacy alpha_out;
    # stored: the chain's RootProp
    "ROOT_PROP": (("site", "stored"), "site"),
    # site: 0.41 x MinerBurned; slot: the subnet's own miner slot of SubnetEmissionWeights x MinerBurned
    "BURN_PCT": (("site", "slot"), "site"),
    # the four CSV yield columns. site: 0.41 alpha of each block's alpha-out emission, less the site's root share,
    # over TotalAlphaStaked; stake: the observed yields (the next block's validator alpha over the staked base S0)
    "YIELD_BASE": (("site", "stake"), "site"),
    # the selling scenario of today's forecast columns (forecast.legacy). ROOT_SELL all: root sells the alpha it is
    # paid at each epoch drain (the price-drop and net 4-week columns); MINER_SELL all: the miners sell their pay too
    # (est_yield_per_4week% and yield_4wpct only); MINER_SELL none: they keep it. ROOT_SELL none parses but is refused
    # at start (forecast.legacy.refused): this release runs no scenario where root keeps its alpha.
    "ROOT_SELL": (("all", "none"), "all"),
    "MINER_SELL": (("all", "none"), "all"),
}


class ChoiceError(ValueError):
    """One bad choice; its message is one line naming the setting and its allowed values."""


@dataclass(frozen=True)
class Choices:
    """One run's choices, checked when made. The field names are the settings' names in lower case."""
    alpha_out: str = OPTIONS["ALPHA_OUT"][1]
    alpha_held: str = OPTIONS["ALPHA_HELD"][1]
    alpha_burned: str = OPTIONS["ALPHA_BURNED"][1]
    root_prop: str = OPTIONS["ROOT_PROP"][1]
    burn_pct: str = OPTIONS["BURN_PCT"][1]
    yield_base: str = OPTIONS["YIELD_BASE"][1]
    root_sell: str = OPTIONS["ROOT_SELL"][1]
    miner_sell: str = OPTIONS["MINER_SELL"][1]

    def __post_init__(self):
        for name, (allowed, _) in OPTIONS.items():
            value = getattr(self, name.lower())
            if value not in allowed:
                raise ChoiceError(f"{name} must be one of {', '.join(allowed)}, not {value!r}")

    def as_meta(self):
        """{setting name: value} of every choice, in the order above: what meta.choices records."""
        return {field.name.upper(): getattr(self, field.name) for field in fields(self)}


DEFAULT = Choices()


def parse(env: Mapping[str, str]) -> Choices:
    """The choices named in env (the environment, or a meta.choices mapping); an unset name takes the default. An
    empty value is a bad value, as for every other setting. ChoiceError names the first bad one."""
    return Choices(**{name.lower(): env[name] for name in OPTIONS if name in env})
