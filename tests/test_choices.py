"""The modelling choices (dtaostats/choices.py): parsing, the error a bad value gives, and what each option does to
the legacy keys of golden block 2 (tests/fixtures/golden-9631888/)."""

import dataclasses

import pytest

from dtaostats import choices, fields, writer
from .test_yields import snapshot_of

NAMES = ("ALPHA_OUT", "ALPHA_HELD", "ALPHA_BURNED", "ROOT_PROP", "BURN_PCT", "YIELD_BASE", "ROOT_SELL", "MINER_SELL")
DEFAULTS = {"ALPHA_OUT": "chain", "ALPHA_HELD": "site", "ALPHA_BURNED": "site", "ROOT_PROP": "site",
            "BURN_PCT": "site", "YIELD_BASE": "site", "ROOT_SELL": "all", "MINER_SELL": "all"}
# The keys of `observed` that are the chain's own numbers: the same whatever the choices
CHAIN_KEYS = ("alpha_out_rao", "alpha_out_unburned", "alpha_burned_counter", "root_prop_stored", "burn_share",
              *(key for key, *_ in fields.YIELDS), "alpha_burned_rao", "root_prop_bits")


def test_the_defaults():
    assert tuple(choices.OPTIONS) == NAMES
    assert choices.parse({}) == choices.DEFAULT == choices.Choices()
    assert choices.DEFAULT.as_meta() == DEFAULTS
    assert {name: options[1] for name, options in choices.OPTIONS.items()} == DEFAULTS


def test_parse_reads_only_the_eight_names_and_leaves_the_others_at_their_defaults():
    env = {"ALPHA_OUT": "site", "BURN_PCT": "slot", "PATH": "/usr/bin", "alpha_held": "unburned"}
    chosen = choices.parse(env)
    assert chosen.as_meta() == {**DEFAULTS, "ALPHA_OUT": "site", "BURN_PCT": "slot"}
    assert env == {"ALPHA_OUT": "site", "BURN_PCT": "slot", "PATH": "/usr/bin", "alpha_held": "unburned"}


def test_every_option_parses_and_as_meta_parses_back():
    for name, (allowed, default) in choices.OPTIONS.items():
        assert len(allowed) == 2 and default in allowed
        for value in allowed:
            chosen = choices.parse({name: value})
            assert chosen.as_meta() == {**DEFAULTS, name: value}
            assert choices.parse(chosen.as_meta()) == chosen


@pytest.mark.parametrize("name, value", [("ALPHA_OUT", "both"), ("YIELD_BASE", ""), ("ROOT_SELL", "All"),
                                         ("BURN_PCT", " slot"), ("MINER_SELL", "0")])
def test_a_bad_value_names_the_setting_and_its_allowed_values(name, value):
    allowed = ", ".join(choices.OPTIONS[name][0])
    with pytest.raises(choices.ChoiceError) as caught:
        choices.parse({name: value})
    assert str(caught.value) == f"{name} must be one of {allowed}, not {value!r}"
    assert isinstance(caught.value, ValueError)


def test_the_choices_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        choices.DEFAULT.alpha_out = "site"


@pytest.fixture(scope="module")
def snap():
    """The snapshot of golden block 2."""
    return snapshot_of()


def rows(snap, **env):
    return {netuid: (legacy, observed, site) for netuid, legacy, observed, site, _ in
            writer.rows(snap, None, choices.parse(env))}


@pytest.fixture(scope="module")
def default(snap):
    return rows(snap)


@pytest.mark.parametrize("name, value, legacy_key, observed_key", [
    ("ALPHA_HELD", "unburned", "alpha_held", "alpha_out_unburned"),
    ("ALPHA_BURNED", "counter", "alpha_burned", "alpha_burned_counter"),
    ("ROOT_PROP", "stored", "root_prop", "root_prop_stored"),
    ("BURN_PCT", "slot", "burnpct", "burn_share"),
])
def test_each_option_makes_the_legacy_key_its_observed_twin(snap, default, name, value, legacy_key, observed_key):
    """On all 128 golden rows the option's legacy key is the observed key; at the default it is the site's
    meaning (equal on no row, or on the 69 rows with MinerBurned 0 for burnpct)."""
    ours = rows(snap, **{name: value})
    assert len(ours) == 128
    assert sum(ours[n][0][legacy_key] == ours[n][1][observed_key] for n in ours) == 128
    assert sum(default[n][0][legacy_key] == default[n][1][observed_key] for n in ours) == (
        69 if name == "BURN_PCT" else 0)
    assert all(ours[n][1][key] == default[n][1][key] for n in ours for key in CHAIN_KEYS)


# The keys of `observed` each other option changes: the five made from the chosen inputs, and no other
FOLLOW = {
    ("ALPHA_OUT", "site"): {"alpha_burned_pct"},
    ("ALPHA_HELD", "unburned"): {"alpha_held_rao", "eq_price", "low_ratio_pct", "liq_ratio_pct"},
    ("ALPHA_BURNED", "counter"): {"alpha_burned_pct"},
    ("ROOT_PROP", "stored"): set(),
    ("BURN_PCT", "slot"): set(),
    ("YIELD_BASE", "stake"): set(),
    ("ROOT_SELL", "none"): set(),
    ("MINER_SELL", "none"): set(),
}


@pytest.mark.parametrize("name, value", list(FOLLOW))
def test_observed_is_the_chains_but_for_five_keys_made_from_the_chosen_inputs(snap, default, name, value):
    """Against the defaults on the 128 golden rows, each option changes exactly these observed keys (README, Modelling
    choices): alpha_burned_pct follows ALPHA_OUT and ALPHA_BURNED; alpha_held_rao, eq_price, low_ratio_pct and
    liq_ratio_pct follow ALPHA_HELD. ROOT_SELL=none, which the start refuses, is taken here with MINER_SELL=none, on
    the rows alone."""
    env = {name: value, **({"MINER_SELL": "none"} if name == "ROOT_SELL" else {})}
    ours = rows(snap, **env)
    assert {key for n in ours for key in ours[n][1] if ours[n][1][key] != default[n][1][key]} == FOLLOW[name, value]
    assert set(choices.OPTIONS) == {setting for setting, _ in FOLLOW}


def test_alpha_out_chain_is_subnetalphaout_and_site_adds_the_sites_patch(snap, default):
    site = rows(snap, ALPHA_OUT="site")
    assert all(default[n][0]["alpha_out"] == int(default[n][1]["alpha_out_rao"]) / 10**9 for n in default)
    assert all(site[n][0]["alpha_out"] == (int(site[n][1]["alpha_out_rao"]) + fields.SITE_ALPHA_OUT_PATCH.get(n, 0))
               / 10**9 for n in default)
    assert sum(site[n][0]["alpha_out"] != default[n][0]["alpha_out"] for n in default) == 65
    assert all(site[n][1][key] == default[n][1][key] for n in default for key in CHAIN_KEYS)


def test_the_default_alpha_held_is_total_alpha_staked_plus_protocol_alpha(snap, default):
    direct = fields.snapshot_fields(snap)
    assert all(int(default[n][1]["alpha_held_rao"]) == direct[n]["alpha_staked"] + direct[n]["alpha_protocol"]
               == round(default[n][0]["alpha_held"] * 10**9) for n in default)


def test_yield_base_stake_puts_the_observed_yields_in_todays_columns(snap, default):
    stake = rows(snap, YIELD_BASE="stake")
    keys = [key for key, *_ in fields.YIELDS]
    assert all(stake[n][2]["legacy_yields"] == {key: stake[n][1][key] for key in keys} for n in stake)
    assert sum(default[n][2]["legacy_yields"] != stake[n][2]["legacy_yields"] for n in stake) == 128


def test_the_sell_choices_change_no_row(snap, default):
    """The selling choices feed only today's forecast columns (tests/test_sim_publish.py; the start refuses
    ROOT_SELL=none, taken here on the rows alone): meta.choices records them, every row's own values stay the same."""
    assert rows(snap, ROOT_SELL="none", MINER_SELL="none") == default
