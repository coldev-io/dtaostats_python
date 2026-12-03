"""Settings: environment variables, overridden by command-line options.

Every setting has a default that suits a subtensor node on the same host,
so the service starts with no configuration at all.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from .rpc import NodeClient
from .simulate import SCENARIOS, Scenario

# name -> (default, what it is). The names are the environment variables.
SETTINGS = {
    "NODE_URL": ("ws://127.0.0.1:9944", "subtensor node; ws:// and http:// are the same port"),
    "OUT_DIR": ("out", "where the files are written"),
    "HORIZONS": ("1d=7200,1w=50400,4w=201600", "projection horizons as label=blocks"),
    "SCENARIOS": ("hold,miners_sell,all_sell", "who sells: a built-in name or name=miners:owner:root"),
    "HEAD": ("best", "which head to follow: best or finalized"),
    "WORKERS": ("2", "projections computed at the same time"),
    "KEEP_BLOCKS": ("50", "per-block files kept in OUT_DIR/blocks; 0 writes none"),
    "CSV": ("1", "also write dtaostats.csv: 1 or 0"),
    "LOG_EVERY": ("25", "blocks between two summary lines in the log"),
    "LOG_LEVEL": ("INFO", "DEBUG, INFO or WARNING"),
}

POLL_SECONDS = 0.5  # how often the head is asked for, once a new block is due


@dataclass(frozen=True)
class Config:
    node_url: str
    out_dir: str
    horizons: dict[str, int]
    scenarios: tuple[Scenario, ...]
    head: str
    workers: int
    keep_blocks: int
    csv: bool
    log_every: int
    log_level: str


def load(overrides: dict[str, str | None] | None = None, environ: dict[str, str] | None = None) -> Config:
    """Build the configuration. Raises ValueError naming the setting that is wrong."""
    environ = os.environ if environ is None else environ
    overrides = overrides or {}

    def raw(name: str) -> str:
        value = overrides.get(name)
        if value is None:
            value = environ.get(name)
        # An empty variable means "not set": compose files pass ${NAME:-} through.
        return SETTINGS[name][0] if value is None or value.strip() == "" else value.strip()

    def parsed(name: str, parse):
        try:
            return parse(raw(name))
        except ValueError as error:
            raise ValueError(f"{name}={raw(name)!r}: {error}") from None

    return Config(
        node_url=parsed("NODE_URL", _node_url),
        out_dir=raw("OUT_DIR"),
        horizons=parsed("HORIZONS", parse_horizons),
        scenarios=parsed("SCENARIOS", parse_scenarios),
        head=parsed("HEAD", lambda text: _one_of(text.lower(), ("best", "finalized"))),
        workers=parsed("WORKERS", lambda text: _whole(text, minimum=1)),
        keep_blocks=parsed("KEEP_BLOCKS", lambda text: _whole(text, minimum=0)),
        csv=parsed("CSV", lambda text: _one_of(text.lower(), ("1", "0", "true", "false", "yes", "no")) in ("1", "true", "yes")),
        log_every=parsed("LOG_EVERY", lambda text: _whole(text, minimum=1)),
        log_level=parsed("LOG_LEVEL", lambda text: _one_of(text.upper(), ("DEBUG", "INFO", "WARNING"))),
    )


def parse_horizons(text: str) -> dict[str, int]:
    """`1d=7200,1w=50400` -> {"1d": 7200, "1w": 50400}; `none` means no projection."""
    if text.lower() == "none":
        return {}
    horizons = {}
    for part in text.split(","):
        label, _, blocks = part.strip().partition("=")
        if not re.fullmatch(r"[A-Za-z0-9_]+", label):
            raise ValueError(f"{part.strip()!r} is not label=blocks")
        if label in horizons:
            raise ValueError(f"label {label!r} is used twice")
        horizons[label] = _whole(blocks, minimum=1)
    return horizons


def parse_scenarios(text: str) -> tuple[Scenario, ...]:
    """Built-in names, or `name=miners:owner:root` with the fraction each group sells."""
    scenarios = []
    for part in text.split(","):
        name, custom, fractions = part.strip().partition("=")
        if not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise ValueError(f"{part.strip()!r} is not a scenario name")
        if any(scenario.name == name for scenario in scenarios):
            raise ValueError(f"scenario {name!r} is listed twice")
        if custom:
            values = [_fraction(value) for value in fractions.split(":")]
            if len(values) != 3:
                raise ValueError(f"{name} needs three fractions, miners:owner:root")
            scenarios.append(Scenario(name, *values))
        elif name in SCENARIOS:
            scenarios.append(SCENARIOS[name])
        else:
            raise ValueError(f"unknown scenario {name!r}; built in are {', '.join(SCENARIOS)}")
    return tuple(scenarios)


def _node_url(text: str) -> str:
    NodeClient(text)  # connects to nothing yet, and says what is wrong with an address
    return text


def _whole(text: str, minimum: int) -> int:
    try:
        value = int(text)
    except ValueError:
        raise ValueError("not a whole number") from None
    if value < minimum:
        raise ValueError(f"must be at least {minimum}")
    return value


def _fraction(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{text!r} is not a number") from None
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{text} is not between 0 and 1")
    return value


def _one_of(text: str, allowed: tuple[str, ...]) -> str:
    if text not in allowed:
        raise ValueError(f"must be one of {', '.join(allowed)}")
    return text
