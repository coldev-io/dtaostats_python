"""dtaostats: subnet figures and a no-trading forecast, from a subtensor node.

    python -m dtaostats run                 follow the chain, one JSON+CSV per finalized block
    python -m dtaostats once [--at BLOCK]   one JSON+CSV for a block, then exit
    python -m dtaostats verify [--blocks N] model block N -> N+1 and compare with the chain
    python -m dtaostats health              exit 0 if the output is fresh (for the healthcheck)
"""

import argparse
import logging
import os
import sys
import time

from .config import Config, parse_horizons


def main(argv=None):
    cfg = Config()
    p = argparse.ArgumentParser(prog="dtaostats", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default=cfg.node, help="subtensor node URL (env DTAOSTATS_NODE)")
    p.add_argument("--out", default=cfg.out_dir, help="output directory (env DTAOSTATS_OUT)")
    p.add_argument("--horizons", default=None, help="e.g. 1d,1w,4w (env DTAOSTATS_HORIZONS)")
    p.add_argument("--step", type=int, default=cfg.step, help="blocks per forecast step, 0 = automatic")
    p.add_argument("--log-level", default=cfg.log_level)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run")
    once = sub.add_parser("once")
    once.add_argument("--at", type=int, default=None, help="block number (needs an archive node)")
    once.add_argument("--stdout", action="store_true", help="print the JSON instead of writing files")
    ver = sub.add_parser("verify")
    ver.add_argument("--blocks", type=int, default=20, help="consecutive blocks to check")
    ver.add_argument("--at", type=int, default=None, help="first block (default: recent)")
    health = sub.add_parser("health")
    health.add_argument("--max-age", type=float, default=120.0, help="seconds")
    args = p.parse_args(argv)

    if args.horizons:
        cfg.horizons = parse_horizons(args.horizons)
    cfg.node, cfg.out_dir, cfg.step, cfg.log_level = args.node, args.out, args.step, args.log_level
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-5s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")

    cmd = args.cmd or "run"
    if cmd == "health":
        path = os.path.join(cfg.out_dir, "dtaostats.json")
        try:
            age = time.time() - os.path.getmtime(path)
        except OSError:
            return 1
        return 0 if age <= args.max_age else 1

    from .service import Service
    svc = Service(cfg)
    if cmd == "run":
        svc.run()
    elif cmd == "once":
        svc.once(args.at, to_stdout=args.stdout)
    elif cmd == "verify":
        from .verify import verify
        return verify(svc, args.at, args.blocks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
