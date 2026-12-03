"""Command line: `python -m dtaostats [run | once | verify]`."""

from __future__ import annotations

import argparse
import logging
import sys

from . import __version__, config, output, service, verify
from .rpc import NodeClient, NodeUnavailable, RpcError, loggable
from .snapshot import fetch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m dtaostats",
        description="dtaostats figures and projections for every subnet, straight from a subtensor node.",
        epilog="Settings can also come from the environment: "
        + "; ".join(f"{name} ({text}, default {default!r})" for name, (default, text) in config.SETTINGS.items()),
    )
    parser.add_argument("--version", action="version", version=f"dtaostats-python {__version__}")
    commands = parser.add_subparsers(dest="command")

    def command(name: str, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.add_argument("--node", dest="NODE_URL", metavar="URL", help="subtensor node")
        return sub

    def projecting(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--out", dest="OUT_DIR", metavar="DIR", help="where the files are written")
        sub.add_argument("--horizons", dest="HORIZONS", metavar="LIST", help="such as 1d=7200,4w=201600, or none")
        sub.add_argument("--scenarios", dest="SCENARIOS", metavar="LIST", help="such as hold,miners_sell")
        sub.add_argument("--no-csv", dest="CSV", action="store_const", const="0", help="write no CSV file")

    run = command("run", "follow the chain and write a document for every block (the default)")
    projecting(run)
    run.add_argument("--head", dest="HEAD", choices=("best", "finalized"), help="which head to follow")
    run.add_argument("--workers", dest="WORKERS", metavar="N", help="projections computed at the same time")
    run.add_argument("--keep-blocks", dest="KEEP_BLOCKS", metavar="N", help="per-block files to keep")
    run.add_argument("--log-every", dest="LOG_EVERY", metavar="N", help="blocks between summary lines")

    once = command("once", "write one document and exit")
    projecting(once)
    once.add_argument("--at", type=int, metavar="BLOCK", help="block number (default: the best head)")
    once.add_argument("--stdout", action="store_true", help="print the JSON instead of writing files")

    check = command("verify", "test the model against the chain, block by block")
    check.add_argument("--blocks", type=int, default=1, metavar="N", help="blocks to test (default 1)")
    check.add_argument("--at", type=int, metavar="BLOCK", help="last block of the window (default: finalized head)")

    args = parser.parse_args(argv)
    args.command = args.command or "run"
    try:
        settings = config.load(vars(args))
    except ValueError as error:
        parser.error(str(error))
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )
    writer = None
    try:
        # The output folder is made before anything is asked of the node.
        if args.command == "run" or (args.command == "once" and not args.stdout):
            writer = output.Writer(settings.out_dir, settings.keep_blocks)
        if args.command == "run":
            service.Service(settings, writer=writer).run()
            return 0
        client = NodeClient(settings.node_url)
        if args.command == "verify":
            return _verify(client, args.blocks, args.at)
        return _once(client, settings, args.at, writer)
    except (NodeUnavailable, RpcError) as error:
        logging.error("node %s: %s", loggable(settings.node_url), error)
        return 2
    except OSError as error:  # a node's failures arrive as NodeUnavailable: this is about the files
        logging.error("cannot write to %s: %s", settings.out_dir, error)
        return 2
    except KeyboardInterrupt:
        return 130


def _once(client: NodeClient, settings: config.Config, at: int | None, writer: output.Writer | None) -> int:
    """One document, into `writer` or else to standard output."""
    snap = fetch(client, client.head_hash() if at is None else client.block_hash(at))
    try:
        parent = fetch(client, snap.values["ParentHash"], snap)
    except RpcError:
        parent = None  # the node no longer has that state; the document says the check was not made
    result = service.compute(snap, parent, settings)
    if writer is None:
        sys.stdout.write(result.json_text)
        return 0
    writer.write(result.block, result.json_text, result.csv_text)
    logging.info("block %d written to %s in %.1f s", result.block, settings.out_dir, result.seconds)
    return 0


def _verify(client: NodeClient, blocks: int, at: int | None) -> int:
    if blocks < 1:
        logging.error("--blocks must be at least 1")
        return 2
    check = verify.run(client, blocks, at)
    print(f"model against chain, runtime spec {check.spec_version}")
    print(check.render())
    if not check.ok:
        return 1
    return 2 if check.cut_short else 0


if __name__ == "__main__":
    sys.exit(main())
