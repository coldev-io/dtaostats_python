"""Small shared helpers."""
from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit


def redact_url(url: str) -> str:
    """scheme://host:port only: node URLs may carry credentials, API keys in the path or
    query string, or a private host name worth keeping out of shared logs."""
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        port = f":{p.port}" if p.port else ""
        return f"{p.scheme}://{host}{port}" if p.scheme and host else "<url>"
    except ValueError:
        return "<url>"


class RedactFilter(logging.Filter):
    """Replaces the given URLs by their redacted form in every log record, tracebacks
    included (installed on the root handlers by the command line)."""

    def __init__(self, urls):
        super().__init__()
        self.pairs = [(u, redact_url(u)) for u in urls if u and redact_url(u) != u]

    def _clean(self, text: str) -> str:
        for raw, red in self.pairs:
            text = text.replace(raw, red)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.pairs:
            return True
        record.msg, record.args = self._clean(record.getMessage()), None
        if record.exc_info:
            record.exc_text = self._clean(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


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
