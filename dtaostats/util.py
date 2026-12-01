"""Small shared helpers."""
from __future__ import annotations

import logging
import time


class Timer:
    """Context manager that logs how long a phase took."""

    def __init__(self, label: str, logger: logging.Logger | None = None, level: int = logging.INFO):
        self.label, self.level = label, level
        self.logger = logger or logging.getLogger("dtaostats")

    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.elapsed = time.perf_counter() - self.t0
        self.logger.log(self.level, "%s: %.2fs", self.label, self.elapsed)
