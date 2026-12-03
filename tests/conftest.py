"""Shared test helpers."""

from dtaostats.simulate import Drops


def fake_drops(snap, days, root_sells=True):
    """Made-up price drops, the same for a given subnet and day whatever the other days: for
    tests of the columns and files, which do not need a 28-day simulation."""
    def drop(n, d, extra):
        return d * (0.01 * (n % 7 + 1) + (0.02 if root_sells else 0.0)) + extra

    return {n: Drops(tuple(drop(n, d, 0.0) for d in days), tuple(drop(n, d, 0.5) for d in days))
            for n in snap.subnets}
