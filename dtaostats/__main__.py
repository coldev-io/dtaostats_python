"""dtaostats backend: subnet figures and projections from a subtensor node.

  python -m dtaostats run       loop: one dtaostats.json/.csv per new block
  python -m dtaostats once      one block (the latest, or --block N)
  python -m dtaostats verify    simulate one block and compare with the chain
"""
import argparse
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

from . import output
from .chain import Chain, snapshot_from_dict, snapshot_to_dict
from .metrics import DEFAULT_HORIZONS, DEFAULT_SCHEDULE, compute
from .rpc import Rpc, RpcError
from .verify import verify

log = logging.getLogger('dtaostats')


def parse_horizons(text: str):
    """'day=7200,week=50400,4week=201600' -> (('day', 7200), ...)"""
    out = []
    for part in text.split(','):
        label, _, blocks = part.partition('=')
        out.append((label.strip(), int(blocks)))
    return tuple(out)


def make_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(prog='dtaostats', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('command', choices=['run', 'once', 'verify'])
    p.add_argument('--node', default=env('DTAOSTATS_NODE', 'http://localhost:9944'),
                   help='subtensor node RPC (http(s):// or ws(s)://), env DTAOSTATS_NODE')
    p.add_argument('--out', type=Path, default=Path(env('DTAOSTATS_OUT', 'data')),
                   help='output directory, env DTAOSTATS_OUT')
    p.add_argument('--history', type=int, default=int(env('DTAOSTATS_HISTORY', '0')),
                   help='also keep blocks/<block>.json for the last N blocks (0: off)')
    p.add_argument('--horizons', type=parse_horizons, default=parse_horizons(
        env('DTAOSTATS_HORIZONS', ','.join(f'{l}={b}' for l, b in DEFAULT_HORIZONS))),
        help='projection horizons label=blocks,... (default day=7200,week=50400,4week=201600)')
    p.add_argument('--root-claim', type=float, default=float(env('DTAOSTATS_ROOT_CLAIM', '1.0')),
                   help='share of root dividends (net of validator take) claimed and sold, 0..1')
    p.add_argument('--best', action='store_true', help='follow the best block instead of the finalized one')
    p.add_argument('--block', type=int, help='once/verify: block number (default: latest)')
    p.add_argument('--snapshot', type=Path, help='once: compute from a saved snapshot instead of the node')
    p.add_argument('--save-snapshot', type=Path, help='once: also save the chain snapshot as JSON')
    p.add_argument('--log-level', default=env('DTAOSTATS_LOG_LEVEL', 'INFO'))
    return p.parse_args(argv)


def process(chain, args, block=None, block_hash=None):
    snap = chain.snapshot(block=block, block_hash=block_hash)
    if args.save_snapshot:
        args.save_snapshot.write_text(json.dumps(snapshot_to_dict(snap)))
    t0 = time.monotonic()
    result = compute(snap, args.horizons, DEFAULT_SCHEDULE, args.root_claim)
    output.write(result, args.out, args.history)
    log.info('block %d: %d subnets, read %.1fs (%d rpc calls), simulated %.1fs, root selling %.3f τ/block',
             snap.block, len(result['subnets']), snap.read_seconds, snap.rpc_calls,
             time.monotonic() - t0, result['root_selling'])
    return result


def run(chain, args):
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    last, last_hash, backoff = None, None, 1
    log.info('following %s blocks on %s, writing to %s', 'best' if args.best else 'finalized',
             chain.rpc.url, args.out)
    while not stop:
        try:
            # One cheap call per poll; the header only when the head moved.
            block_hash = chain.rpc.call('chain_getBlockHash' if args.best else 'chain_getFinalizedHead')
            if block_hash == last_hash:
                time.sleep(2)
                continue
            last_hash = block_hash
            number = int(chain.rpc.call('chain_getHeader', block_hash)['number'], 16)
            if last is not None and number > last + 1:
                log.warning('skipped %d block(s): processing takes longer than a block', number - last - 1)
            process(chain, args, block_hash=block_hash)
            last, backoff = number, 1
        except (RpcError, OSError, ValueError, KeyError) as e:
            log.error('block failed: %s; retrying in %ds', e, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
    log.info('stopped')


def main(argv=None):
    args = make_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    if args.command == 'once' and args.snapshot:
        snap = snapshot_from_dict(json.loads(args.snapshot.read_text()))
        output.write(compute(snap, args.horizons, DEFAULT_SCHEDULE, args.root_claim), args.out, args.history)
        return 0
    chain = Chain(Rpc(args.node))
    if args.command == 'run':
        run(chain, args)
    elif args.command == 'once':
        process(chain, args, block=args.block)
    else:
        n = args.block or chain.head()[0]
        ok, lines = verify(chain.snapshot(block=n - 1), chain.snapshot(block=n))
        print('\n'.join(lines))
        return 0 if ok else 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
