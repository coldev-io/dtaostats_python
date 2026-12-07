"""Settings, all from the environment (or the command line), with working defaults."""

import os
from dataclasses import dataclass, field

BLOCKS_PER_DAY = 7200


def parse_horizons(text: str):
    """'1d,1w,4w' or '7200,50400' -> [(label, blocks), ...]."""
    units = {"b": 1, "h": 300, "d": BLOCKS_PER_DAY, "w": 7 * BLOCKS_PER_DAY}
    out = []
    for part in text.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part[-1] in units and part[:-1].replace(".", "", 1).isdigit():
            blocks = int(round(float(part[:-1]) * units[part[-1]]))
        elif part.isdigit():
            blocks = int(part)
        else:
            raise ValueError(f"bad horizon {part!r}: use e.g. 1d, 1w, 4w, 12h or a block count")
        out.append((part, blocks))
    if not out:
        raise ValueError("at least one horizon is needed")
    return sorted(out, key=lambda x: x[1])


@dataclass
class Config:
    node: str = field(default_factory=lambda: os.environ.get("DTAOSTATS_NODE", "ws://127.0.0.1:9944"))
    out_dir: str = field(default_factory=lambda: os.environ.get("DTAOSTATS_OUT", "out"))
    horizons: list = field(default_factory=lambda: parse_horizons(os.environ.get("DTAOSTATS_HORIZONS", "1d,1w,4w")))
    step: int = field(default_factory=lambda: int(os.environ.get("DTAOSTATS_STEP", "0")))  # 0 = automatic
    log_level: str = field(default_factory=lambda: os.environ.get("DTAOSTATS_LOG_LEVEL", "INFO"))
