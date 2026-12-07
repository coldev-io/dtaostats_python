"""The loop: each new finalized block -> one snapshot -> figures and forecast -> files."""

import logging
import sys
import time
import urllib.error

from . import metrics, output
from .forecast import forecast
from .rpc import Node, RpcError, wait_for_node
from .snapshot import Reader

log = logging.getLogger("dtaostats")

BLOCK_S = 12.0      # the chain's block time
POLL_S = 1.0        # finalized-head check once the next block is due


class Service:
    def __init__(self, cfg):
        self.cfg = cfg
        self.node = Node(cfg.node)
        self.reader = Reader(self.node)
        self._spec = None
        self._spec_hash = None

    def _spec_version(self, block_hash, header):
        # The runtime only changes with an upgrade; asking once per block costs a call,
        # so re-ask only when the header's parent is not the block we last checked.
        if self._spec is None or header["parentHash"] != self._spec_hash:
            self._spec = self.node.runtime_version(block_hash)["specVersion"]
        self._spec_hash = block_hash
        return self._spec

    def compute(self, block_hash, header=None):
        """Read the block and build the JSON and CSV. Returns (json, csv, stats)."""
        calls0, bytes0 = self.node.calls, self.node.bytes
        t0 = time.monotonic()
        header = header or self.node.header(block_hash)
        snap = self.reader.read(block_hash, self._spec_version(block_hash, header))
        t1 = time.monotonic()
        fc = forecast(snap, self.cfg.horizons, self.cfg.step)
        t2 = time.monotonic()
        rows, meta = metrics.build(snap, fc, self.cfg)
        js = output.render_json(snap.timestamp, snap.block, rows, meta)
        cs = output.render_csv(rows)
        t3 = time.monotonic()
        stats = {"block": snap.block, "subnets": len(snap.netuids), "spec": snap.spec_version,
                 "read_ms": (t1 - t0) * 1000, "sim_ms": (t2 - t1) * 1000, "build_ms": (t3 - t2) * 1000,
                 "rpc": self.node.calls - calls0, "kb": (self.node.bytes - bytes0) / 1024}
        return js, cs, stats

    def once(self, at=None, to_stdout=False):
        block_hash = self.node.block_hash(at) if at is not None else wait_for_node(self.node)
        js, cs, st = self.compute(block_hash)
        if to_stdout:
            sys.stdout.buffer.write(js + b"\n")
        else:
            output.write_pair(self.cfg.out_dir, js, cs)
        self._log(st, 0.0)

    def _log(self, st, write_ms, lag_s=None):
        lag = f" lag_s={lag_s:.1f}" if lag_s is not None else ""
        log.info("block=%d subnets=%d spec=%s read_ms=%.0f sim_ms=%.0f build_ms=%.0f write_ms=%.0f "
                 "rpc=%d kb=%.0f%s", st["block"], st["subnets"], st["spec"], st["read_ms"], st["sim_ms"],
                 st["build_ms"], write_ms, st["rpc"], st["kb"], lag)

    def run(self):
        log.info("dtaostats starting: node=%s out=%s horizons=%s", self.cfg.node, self.cfg.out_dir,
                 ",".join(label for label, _ in self.cfg.horizons))
        last, seen = None, 0.0
        calls, nbytes = self.node.calls, self.node.bytes
        while True:
            try:
                # Sleep until the next block is due, then ask once a second: one or two
                # head checks per block instead of a steady poll.
                time.sleep(max(0.0, seen + BLOCK_S - POLL_S - time.monotonic()))
                head = self.node.finalized_head()
                if head == last:
                    time.sleep(POLL_S)
                    continue
                seen = time.monotonic()
                header = self.node.header(head)
                js, cs, st = self.compute(head, header)
                t = time.monotonic()
                output.write_pair(self.cfg.out_dir, js, cs)
                lag = time.time() - self.reader.last_timestamp if self.reader.last_timestamp else None
                # node load since the last line, head checks included
                st["rpc"], st["kb"] = self.node.calls - calls, (self.node.bytes - nbytes) / 1024
                calls, nbytes = self.node.calls, self.node.bytes
                self._log(st, (time.monotonic() - t) * 1000, lag)
                last = head
            except (urllib.error.URLError, OSError, RpcError) as e:
                log.warning("node error: %s; keeping the last output and retrying", e)
                wait_for_node(self.node)
            except KeyboardInterrupt:
                log.info("stopped")
                return
