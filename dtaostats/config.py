"""Every run setting, in one place: read from the environment and checked before any client is made.

A bad value stops the program with one line on stderr and exit 2, and no run (main.main). NODE_URL has no default
in the code, so no test or run can reach a node by accident: the one deploy default is the NODE_URL line of
docker-compose.yml.
"""

import math
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

NODE_SCHEMES = ("http", "https")
WS_SCHEMES = {"ws": "http", "wss": "https"}  # the node's one RPC port answers HTTP JSON-RPC as well
BARE_NODE = re.compile(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):[0-9]{1,5}")  # host:port, no scheme: 0:9944
NODE_FORMS = ", ".join(f"{scheme}://" for scheme in (*NODE_SCHEMES, *WS_SCHEMES)) + " or host:port"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
MAX_SECONDS = 60.0  # the most REQUEST_SPACING and POLL_SECONDS may be
MAX_CATCH_UP = 7200  # the most CATCH_UP_BLOCKS may be: one day of blocks
DEFAULT_FORECAST_STEP = 1800  # FORECAST_STEP's default: blocks per forecast step (1 = the exact engine)
DEFAULTS = {
    "REQUEST_SPACING": "0.0",  # seconds per JSON-RPC request; rpc.PUBLIC_SPACING is the floor on a public endpoint
    "POLL_SECONDS": "1.0",  # the wait before the next look at the finalized head when it has not moved
    "RETENTION_BLOCKS": "7200",  # the newest block files kept in <OUT_DIR>/blocks; 0 keeps none
    "CATCH_UP_BLOCKS": "100",  # the furthest behind the head the loop still writes every block; further, it jumps
    "HORIZONS": "7200,50400,201600",  # the forecast horizons in blocks: 1 day, 1 week, 4 weeks
    "SIM_WORKERS": "3",  # the forecast's child processes: its scenarios run this many at a time
    "FORECAST_STEP": str(DEFAULT_FORECAST_STEP),  # blocks per forecast step; 1 = the exact engine
    "OUT_DIR": "/data",
    "LOG_LEVEL": "INFO",
}
RETIRED = ("RUN_EVERY_BLOCKS",)  # gone: every finalized block is written; a value set is ignored, with one WARN


class ConfigError(ValueError):
    """One bad setting; its message is the one line the program prints before it exits 2."""


@dataclass(frozen=True)
class Config:
    node_url: str
    request_spacing: float
    poll_seconds: float
    retention_blocks: int
    horizons: tuple
    out_dir: str
    log_level: str
    catch_up_blocks: int = 100
    sim_workers: int = 3
    forecast_step: int = DEFAULT_FORECAST_STEP


def node_url(value):
    """NODE_URL as the program reads it, else None (unset, empty, blank, white space, other schemes). The schemes
    in NODE_SCHEMES stand as given; ws and wss read as their WS_SCHEMES partner; a bare host:port (0:9944,
    127.0.0.1:9944, [::1]:9944) reads with the first of NODE_SCHEMES."""
    value = value or ""
    if value.split() != [value]:
        return None
    scheme, sep, rest = value.partition("://")
    if not sep:
        port = value.rpartition(":")[2]
        return f"{NODE_SCHEMES[0]}://{value}" if BARE_NODE.fullmatch(value) and 0 < int(port) < 65536 else None
    scheme = WS_SCHEMES.get(scheme, scheme)
    return f"{scheme}://{rest}" if scheme in NODE_SCHEMES and rest else None


def read_as(value):
    """Why NODE_URL is read in another form than given (a ws scheme, or a bare host:port), else None."""
    url = node_url(value)
    if url is None or url == value:
        return None
    given = value.partition("://")[0] + "://" if "://" in value else "host:port"
    return f"{given} as {url.partition('://')[0]}://"


def shown(url):
    """The URL as the logs and meta.settings show it: scheme://host:port only (the port when the URL names one). A
    user, password, path or query is never shown: a node URL may carry a key."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"


def _seconds(name, value, zero_ok):
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if math.isfinite(number) and (number >= 0 if zero_ok else number > 0) and number <= MAX_SECONDS:
        return number
    low = "from 0" if zero_ok else "above 0"
    raise ConfigError(f"{name} must be a number of seconds {low} up to {MAX_SECONDS:g}, not {value!r}")


def _blocks(name, value, least, most=None):
    if re.fullmatch(r"[0-9]+", value) and least <= int(value) <= (int(value) if most is None else most):
        return int(value)
    span = f"{least} or more" if most is None else f"{least} to {most}"
    raise ConfigError(f"{name} must be a whole number of blocks ({span}), not {value!r}")


def _horizons(value):
    parts = value.split(",")
    if all(re.fullmatch(r"[0-9]+", part) for part in parts):
        numbers = tuple(map(int, parts))
        if numbers[0] > 0 and all(a < b for a, b in zip(numbers, numbers[1:])):
            return numbers
    raise ConfigError(f"HORIZONS must be positive whole block counts, comma-separated and strictly increasing, "
                      f"not {value!r}")


def _workers(value):
    if value in ("1", "2", "3"):
        return int(value)
    raise ConfigError(f"SIM_WORKERS must be 1, 2 or 3 (the forecast's three scenarios), not {value!r}")


def load(environ=os.environ):
    """The settings from `environ`, each checked; ConfigError names the first bad one. An empty value is a bad
    value, not the default (docker-compose.yml passes "-" defaults, so only an unset name takes the default)."""
    url = node_url(environ.get("NODE_URL"))
    if url is None:  # the value is not echoed: a node URL may carry a key
        raise ConfigError(f"NODE_URL must name a subtensor node, {NODE_FORMS}; the program has no default")
    value = {name: environ.get(name, default) for name, default in DEFAULTS.items()}
    out_dir = value["OUT_DIR"]
    if not out_dir or not os.path.isdir(out_dir):
        raise ConfigError(f"OUT_DIR must be an existing directory, not {out_dir!r}")
    level = value["LOG_LEVEL"].upper()
    if level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, not {value['LOG_LEVEL']!r}")
    return Config(
        node_url=url,
        request_spacing=_seconds("REQUEST_SPACING", value["REQUEST_SPACING"], zero_ok=True),
        poll_seconds=_seconds("POLL_SECONDS", value["POLL_SECONDS"], zero_ok=False),
        retention_blocks=_blocks("RETENTION_BLOCKS", value["RETENTION_BLOCKS"], 0),
        horizons=_horizons(value["HORIZONS"]),
        out_dir=out_dir,
        log_level=level,
        catch_up_blocks=_blocks("CATCH_UP_BLOCKS", value["CATCH_UP_BLOCKS"], 1, MAX_CATCH_UP),
        sim_workers=_workers(value["SIM_WORKERS"]),
        forecast_step=_blocks("FORECAST_STEP", value["FORECAST_STEP"], 1),
    )
