"""The last finished forecast run on disk: OUT_DIR/state/forecast.json, written by a temp file and a rename, and read
back at start, so a restart shows that run again at once (while it is not stale: publish.view)."""

import json
import logging
import os

from .. import writer
from .publish import Run

FOLDER = "state"
NAME = "forecast.json"

log = logging.getLogger("dtaostats")


def path(out_dir):
    return os.path.join(out_dir, FOLDER, NAME)


def save(out_dir, run):
    os.makedirs(os.path.join(out_dir, FOLDER), exist_ok=True)
    writer.replace_file(path(out_dir), json.dumps(run.to_json(), allow_nan=False))


def load(out_dir, horizons, step_k=1):
    """The saved run, or None: none saved, unreadable (one WARN line), or made with other HORIZONS or another
    FORECAST_STEP (one INFO line)."""
    try:
        with open(path(out_dir), encoding="utf-8") as f:
            run = Run.from_json(json.load(f))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        log.warning("forecast state %s is not readable (%s): not used", path(out_dir), error)
        return None
    if run.horizons != tuple(horizons):
        log.info("forecast state from block %d has HORIZONS=%s, not %s: not used", run.block,
                 ",".join(map(str, run.horizons)), ",".join(map(str, horizons)))
        return None
    if run.step_k != step_k:
        log.info("forecast state from block %d has FORECAST_STEP=%d, not %d: not used", run.block, run.step_k, step_k)
        return None
    log.info("forecast state loaded: the run from block %d", run.block)
    return run
